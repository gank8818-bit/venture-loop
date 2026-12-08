"""Protocol example: no harness, filesystem, account or network effects."""
import json
import sys


def main() -> int:
    try:
        req = json.load(sys.stdin)
        invocation = req.get("invocation_id")
        if req.get("schema") != "venture-loop/request-v1" or not isinstance(invocation, str) or not invocation:
            return 2
    except (AttributeError, UnicodeError, ValueError):
        return 2
    print(json.dumps({"schema": "venture-loop/result-v1", "invocation_id": invocation, "status": "hold",
                      "reason": "WORKER_NOT_PROVISIONED", "output": {}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
