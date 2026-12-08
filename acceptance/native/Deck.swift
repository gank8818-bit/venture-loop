import Foundation

struct FieldCard: Equatable {
    let id: Int
    let title: String
    let habitat: String
    let note: String

    var number: String { id < 10 ? "0\(id)" : String(id) }
}

struct CardDeck {
    private static let starters = [
        FieldCard(id: 3, title: "Granite Ridge", habitat: "Upland",
                  note: "Pale lichen follows the rain channels on the exposed slab."),
        FieldCard(id: 2, title: "Kelp Line", habitat: "Coast",
                  note: "Small crabs shelter in the shade beneath stranded kelp."),
        FieldCard(id: 1, title: "Evening Meadow", habitat: "Grassland",
                  note: "Moths gather around yarrow as the light drops."),
    ]
    private static let samples = [
        FieldCard(id: 4, title: "Tide Pool Transect", habitat: "Coast",
                  note: "Three anemones are visible along the edge of a shallow pool."),
        FieldCard(id: 5, title: "Basalt Outcrop", habitat: "Upland",
                  note: "Tiny fern fronds unfurl in a shaded crack in the stone."),
        FieldCard(id: 6, title: "Reed Bed Survey", habitat: "Wetland",
                  note: "Dragonflies skim the water between reed stems."),
    ]

    private(set) var cards = starters

    var remainingSamples: Int { Self.samples.count - (cards.count - Self.starters.count) }

    mutating func addSample() -> FieldCard? {
        guard remainingSamples > 0 else { return nil }
        let next = Self.samples[cards.count - Self.starters.count]
        cards.insert(next, at: 0)
        return next
    }

    func search(_ query: String) -> [FieldCard] {
        let words = Self.fold(query).split(whereSeparator: \.isWhitespace)
        guard !words.isEmpty else { return cards }
        return cards.filter { card in
            let text = Self.fold("\(card.title)\n\(card.habitat)\n\(card.note)")
            return words.allSatisfy { text.contains($0) }
        }
    }

    private static func fold(_ text: String) -> String {
        text.folding(options: [.caseInsensitive, .diacriticInsensitive],
                     locale: Locale(identifier: "en_US_POSIX"))
    }
}

struct ModelTestResult: Encodable {
    var ok: Bool { failed.isEmpty }
    var checks: [String] = []
    var failed: [String] = []
    var finalCount = 0

    enum CodingKeys: String, CodingKey { case ok, checks, failed, finalCount }

    func encode(to encoder: Encoder) throws {
        var output = encoder.container(keyedBy: CodingKeys.self)
        try output.encode(ok, forKey: .ok)
        try output.encode(checks, forKey: .checks)
        if !ok { try output.encode(failed, forKey: .failed) }
        try output.encode(finalCount, forKey: .finalCount)
    }

    mutating func check(_ name: String, _ condition: Bool) {
        if condition { checks.append(name) } else { failed.append(name) }
    }
}

func testDeck() -> ModelTestResult {
    var report = ModelTestResult()
    var deck = CardDeck()
    report.check("starter-order", deck.cards.map(\.id) == [3, 2, 1] && deck.remainingSamples == 3)
    report.check("blank-search", deck.search("  \t\n") == deck.cards)
    report.check("folded-search-across-fields", deck.search("  KÉLP\tCOAST crabs").map(\.id) == [2])
    report.check("all-terms-required", deck.search("kelp granite").isEmpty)
    report.check("sample-absent-before-add", deck.search("tide pool").isEmpty)

    let first = deck.addSample()
    report.check("first-add-prepends-card", first?.title == "Tide Pool Transect"
                 && deck.cards.map(\.id) == [4, 3, 2, 1] && deck.remainingSamples == 2)
    report.check("sample-visible-in-search", deck.search("tide pool").map(\.id) == [4])
    report.check("search-preserves-deck-order", deck.search("coast").map(\.id) == [4, 2]
                 && deck.search(" ") == deck.cards)

    let next = deck.addSample()
    let last = deck.addSample()
    report.check("remaining-samples-in-order", next?.id == 5 && last?.id == 6
                 && deck.cards.map(\.id) == [6, 5, 4, 3, 2, 1])
    let fullDeck = deck.cards
    report.check("exhaustion-does-not-mutate-deck", deck.addSample() == nil
                 && deck.remainingSamples == 0 && deck.cards == fullDeck)
    report.check("fresh-session-resets-deck", CardDeck().cards.map(\.id) == [3, 2, 1])
    report.finalCount = deck.cards.count
    return report
}
