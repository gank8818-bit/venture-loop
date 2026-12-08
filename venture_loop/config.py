"""Parse a small checked graph; the workflow is data, never executable code."""
from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ID = re.compile(r"[a-z][a-z0-9_]{0,47}\Z")
CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
MACOS_VERSION = re.compile(r"[0-9]{1,2}\.[0-9]{1,2}(?:\.[0-9]{1,2})?")
TERMINALS = {"@succeeded", "@held", "@awaiting_review"}
SCHEDULE = ("shortlist", "shortlist_cutoff", "brief", "creation", "video_not_before")
LANES = ("shortlist", "brief", "creation", "release", "video")
CAPABILITIES = {"answer", "inspect", "build", "verify", "release", "media", "feedback", "preview"}
CONTROLS = {
    "prepare_brief": ("brief", set()),
    "approval_gate": ("creation", {"BUILD", "MODIFY", "STOP"}),
    "lock_scope": ("creation", set()),
    "review_gate": ("creation", {"PASS", "REWORK", "HOLD"}),
    "feedback_context": ("creation", set()),
    "seal_package": ("creation", set()),
    "release_gate": ("release", set()),
    "video_gate": ("video", set()),
}
TASK_LANES = {
    "generate_shortlist": "shortlist",
    **dict.fromkeys(("approve", "research", "market_research", "customer_validation", "plan", "build",
                    "frontend", "backend", "verify", "review", "repair", "learn", "finalize"), "creation"),
    **dict.fromkeys(("publish_release", "publish_site", "collect_feedback"), "release"),
    **dict.fromkeys(("capture", "music", "render", "preview"), "video"),
}
TASK_CAPS = {
    **dict.fromkeys(("generate_shortlist", "approve", "customer_validation", "plan", "learn", "finalize"), "answer"),
    **dict.fromkeys(("research", "market_research", "review"), "inspect"),
    **dict.fromkeys(("build", "frontend", "backend", "repair"), "build"),
    **dict.fromkeys(("publish_release", "publish_site"), "release"),
    **dict.fromkeys(("capture", "music", "render"), "media"),
    "verify": "verify", "collect_feedback": "feedback", "preview": "preview",
}
REQUIRED = {
    "shortlist": {"generate_shortlist"},
    "brief": {"prepare_brief"},
    "creation": {"approve", "approval_gate", "lock_scope", "build", "verify", "review", "review_gate",
                 "repair", "finalize", "seal_package"},
    "release": {"release_gate", "publish_release", "publish_site"},
    "video": {"video_gate", "capture", "music", "render", "preview"},
}


class ConfigError(ValueError):
    pass


def check(ok: bool, message: str) -> None:
    if not ok:
        raise ConfigError(message)


def fields(value: object, required: set[str], optional: set[str], where: str) -> None:
    check(isinstance(value, dict), f"{where}: expected a table")
    keys = set(value)
    check(required <= keys, f"{where}: missing {', '.join(sorted(required - keys))}")
    check(keys <= required | optional, f"{where}: unknown {', '.join(sorted(keys - required - optional))}")


def text(value: object, bound: int = 140) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) <= bound and len(value) <= bound


def normalize_macos_version(value: object) -> str | None:
    """Read a numeric deployment version, treating an omitted patch as zero."""
    if not isinstance(value, str) or not MACOS_VERSION.fullmatch(value):
        return None
    major, minor, *patch = map(int, value.split("."))
    return f"{major}.{minor}" + (f".{patch[0]}" if patch and patch[0] else "")


@dataclass(frozen=True)
class Workflow:
    source: str
    digest: str
    studio: str
    timezone: str
    schedule: dict
    themes: list[dict]
    lanes: dict[str, dict]
    architectures: tuple[str, ...] = ("arm64", "x86_64")
    delivery: str = "public"
    rehearsal_subject: dict | None = None
    minimum_macos: str | None = None

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @classmethod
    def from_file(cls, path: Path) -> Workflow:
        try:
            with path.open("rb") as handle:
                raw = handle.read(262_145)
            check(len(raw) <= 262_144, "Workflow exceeds 256 KiB")
            return cls.parse(raw.decode("utf-8"))
        except (OSError, UnicodeError) as exc:
            raise ConfigError(f"Cannot read the UTF-8 workflow: {exc}") from exc

    @classmethod
    def parse(cls, source: str) -> Workflow:
        try:
            data = tomllib.loads(source)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"Invalid TOML: {exc}") from exc
        fields(data, {"schema", "studio", "schedule", "campaign", "lanes"}, {"target"}, "workflow")
        check(type(data["schema"]) is int and data["schema"] == 1, "schema must be 1")
        studio, schedule, campaign, lanes = (data[key] for key in ("studio", "schedule", "campaign", "lanes"))
        fields(studio, {"name", "timezone"}, {"minimum_macos"}, "studio")
        check(text(studio["name"]) and text(studio["timezone"], 80), "Invalid name or timezone")
        minimum_macos = normalize_macos_version(studio.get("minimum_macos"))
        check("minimum_macos" not in studio or minimum_macos is not None,
              'studio.minimum_macos must be a version string like "15.0" or "15.0.1"')
        try:
            ZoneInfo(studio["timezone"])
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ConfigError("studio.timezone must name an installed IANA zone") from exc
        fields(schedule, set(SCHEDULE), set(), "schedule")
        for key in SCHEDULE:
            check(isinstance(schedule[key], str) and bool(CLOCK.fullmatch(schedule[key])), f"schedule.{key}: use HH:MM (24 h)")
        check(schedule["shortlist_cutoff"] < schedule["brief"] <= schedule["creation"] <= schedule["video_not_before"] < schedule["shortlist"],
              "Schedule must follow cutoff → brief → Creation → video → evening shortlist")
        fields(campaign, {"days", "themes"}, set(), "campaign")
        check(type(campaign["days"]) is int and campaign["days"] == 7, "This studio contract requires a seven-day campaign")
        themes = campaign["themes"]
        check(isinstance(themes, list) and len(themes) == 7, "Provide exactly seven campaign themes")
        for day, theme in enumerate(themes, 1):
            fields(theme, {"label", "focus"}, set(), f"theme {day}")
            check(text(theme["label"]) and text(theme["focus"], 4_000), f"theme {day}: invalid label or focus")
        opts = data.get("target", {})
        fields(opts, set(), {"architectures", "delivery", "rehearsal_subject"}, "target")
        architectures = opts.get("architectures", ["arm64", "x86_64"])
        check(isinstance(architectures, list) and 1 <= len(architectures) <= 2 and
              all(a in ("arm64", "x86_64") for a in architectures) and len(set(architectures)) == len(architectures),
              "target.architectures must name distinct arm64 and/or x86_64 Mac targets")
        delivery = opts.get("delivery", "public")
        check(delivery in ("public", "private"), "target.delivery must be public or private")
        subject = opts.get("rehearsal_subject")
        if subject is not None:
            check(delivery == "private", "An explicit rehearsal subject cannot be shipped in a public workflow")
            fields(subject, {"slug", "name", "idea"}, set(), "target.rehearsal_subject")
            check(isinstance(subject["slug"], str) and 2 <= len(subject["slug"]) <= 60 and
                  re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", subject["slug"]) is not None and
                  text(subject["name"], 80) and len(subject["name"].encode("utf-16-le")) <= 160 and
                  text(subject["idea"], 5000), "Invalid private rehearsal subject")
        fields(lanes, set(LANES), set(), "lanes")
        for name in LANES:
            _validate_lane(name, lanes[name])
        return cls(source, hashlib.sha256(source.encode("utf-8")).hexdigest(), studio["name"],
                   studio["timezone"], schedule, themes, {name: lanes[name] for name in LANES},
                   tuple(sorted(architectures)), delivery, subject, minimum_macos)

    def node(self, lane: str, node_id: str) -> dict:
        return next(node for node in self.lanes[lane]["nodes"] if node["id"] == node_id)

    def action(self, lane: str, action: str) -> dict | None:
        return next((node for node in self.lanes[lane]["nodes"] if node["action"] == action), None)

    def lane_projection(self, name: str) -> dict:
        lane = self.lanes[name]
        return {"label": lane["label"], "start": lane["start"], "nodes": [
            {k: n[k] for k in ("id", "label", "kind", "action", "next", "routes", "max_visits") if k in n}
            for n in lane["nodes"]
        ]}

    def projection(self) -> dict:
        return {"lanes": {name: self.lane_projection(name) for name in self.lanes}}

    def action_names(self) -> set[str]:
        return {node["action"] for lane in self.lanes.values() for node in lane["nodes"] if node["kind"] == "task"}


def _validate_lane(name: str, lane: dict) -> None:
    fields(lane, {"label", "start", "nodes"}, set(), name)
    check(text(lane["label"]), f"{name}: invalid lane label")
    check(isinstance(lane["nodes"], list) and 1 <= len(lane["nodes"]) <= 60, f"{name}: provide 1–60 nodes")
    by_id = {}
    actions = set()
    for node in lane["nodes"]:
        fields(node, {"id", "label", "kind", "action"}, {"next", "routes", "capability", "uses", "instruction", "max_visits"}, name)
        ident, action = node["id"], node["action"]
        check(isinstance(ident, str) and bool(ID.fullmatch(ident)) and ident not in by_id, f"{name}: invalid or duplicate node id")
        loc = f"{name}.{ident}"
        check(isinstance(action, str) and bool(ID.fullmatch(action)) and action not in actions, f"{loc}: invalid or duplicate action")
        check(text(node["label"]), f"{loc}: invalid label")
        check(type(node.get("max_visits", 1)) is int and 1 <= node.get("max_visits", 1) <= 11, f"{loc}: max_visits must be 1–11")
        check(action != "repair" or node.get("max_visits", 1) <= 10, f"{loc}: at most ten repairs")
        caps = node.get("capability")
        if node["kind"] == "task":
            check(action not in CONTROLS and TASK_LANES.get(action, name) == name, f"{loc}: task has wrong lane or kind")
            check(isinstance(caps, str) and caps in CAPABILITIES and text(node.get("instruction"), 8_000),
                  f"{loc}: a task needs an instruction and known capability")
            check(TASK_CAPS.get(action, caps) == caps, f"{loc}: built-in task has the wrong capability")
            check("routes" not in node, f"{loc}: only deterministic controls can branch")
        elif node["kind"] == "control":
            check(action in CONTROLS and CONTROLS[action][0] == name, f"{loc}: unknown or misplaced control action")
            check(not {"instruction", "capability", "uses"} & set(node), f"{loc}: worker fields are invalid on controls")
            choices = CONTROLS[action][1]
            if choices:
                fields(node.get("routes"), choices, set(), f"{loc}.routes")
            else:
                check("routes" not in node, f"{loc}: control must use next")
        else:
            raise ConfigError(f"{loc}: kind must be task or control")
        check(("next" in node) != ("routes" in node), f"{loc}: provide exactly one of next or routes")
        by_id[ident] = node
        actions.add(action)
    check(REQUIRED[name] <= actions, f"{name}: missing required actions: {', '.join(sorted(REQUIRED[name] - actions))}")
    check(isinstance(lane["start"], str) and lane["start"] in by_id, f"{name}: start must be a node id")
    edges = {}
    terminal_edges = set()
    for ident, node in by_id.items():
        uses = node.get("uses", [])
        check(isinstance(uses, list) and all(isinstance(item, str) and item in by_id and item != ident for item in uses)
              and len(uses) == len(set(uses)), f"{name}.{ident}: uses must list unique other nodes in this lane")
        destinations = list(node["routes"].values()) if "routes" in node else [node["next"]]
        check(all(isinstance(d, str) and (d in by_id or d in TERMINALS) for d in destinations), f"{name}.{ident}: invalid destination")
        check((name == "video" and "@succeeded" not in destinations) or
              (name != "video" and "@awaiting_review" not in destinations), f"{name}.{ident}: wrong success terminal for lane")
        terminal_edges.update(d for d in destinations if d in TERMINALS)
        edges[ident] = [d for d in destinations if d in by_id]
    check(("@awaiting_review" if name == "video" else "@succeeded") in terminal_edges, f"{name}: missing success terminal")
    seen = set()
    stack = [lane["start"]]
    while stack:
        ident = stack.pop()
        if ident not in seen:
            seen.add(ident)
            stack.extend(edges[ident])
    check(seen == set(by_id), f"{name}: unreachable nodes: {', '.join(sorted(set(by_id) - seen))}")
    finished = set()
    visiting = set()

    def check_bounded(ident: str) -> None:
        if ident in finished or by_id[ident].get("max_visits", 1) > 1:
            return
        check(ident not in visiting, f"{name}: a cycle must include an explicit max_visits > 1")
        visiting.add(ident)
        for child in edges[ident]:
            check_bounded(child)
        visiting.remove(ident)
        finished.add(ident)

    for ident in by_id:
        check_bounded(ident)
