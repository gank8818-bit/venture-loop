import AppKit

@MainActor
private enum Palette {
    static let paper = rgb(0xF0F3EB)
    static let card = rgb(0xFDFFFB)
    static let line = rgb(0xD5E0D4)
    static let ink = rgb(0x192F27)
    static let muted = rgb(0x4B6356)
    static let hero = rgb(0x193C32)
    static let heroText = rgb(0xF8FCF4)
    static let heroNote = rgb(0xD8E8D9)
    static let citron = rgb(0xDAEFA0)
    static let moss = rgb(0xE6EFDA)
    static let mapPaper = rgb(0x244A3E)
    static let contour = rgb(0x739982)

    private static func rgb(_ hex: UInt32) -> NSColor {
        NSColor(srgbRed: CGFloat(hex >> 16 & 255) / 255,
                green: CGFloat(hex >> 8 & 255) / 255,
                blue: CGFloat(hex & 255) / 255, alpha: 1)
    }
}

@MainActor
private func label(_ text: String, size: CGFloat, weight: NSFont.Weight = .regular,
                   color: NSColor = Palette.ink) -> NSTextField {
    let field = NSTextField(labelWithString: text)
    field.translatesAutoresizingMaskIntoConstraints = false
    field.font = .systemFont(ofSize: size, weight: weight)
    field.textColor = color
    field.lineBreakMode = .byTruncatingTail
    return field
}

private class Panel: NSView {
    init(fill: NSColor, radius: CGFloat, border: NSColor? = nil) {
        super.init(frame: .zero)
        translatesAutoresizingMaskIntoConstraints = false
        wantsLayer = true
        layer?.backgroundColor = fill.cgColor
        layer?.cornerRadius = radius
        layer?.borderColor = border?.cgColor
        layer?.borderWidth = border == nil ? 0 : 1
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("No nibs") }
}

/// Decorative topographic linework, drawn locally with AppKit.
private final class ContourMark: NSView {
    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        let panel = NSBezierPath(roundedRect: bounds, xRadius: 12, yRadius: 12)
        panel.addClip()
        Palette.mapPaper.setFill()
        panel.fill()

        let center = NSPoint(x: bounds.midX, y: bounds.midY)
        Palette.contour.setStroke()
        for ring in 0..<5 {
            let scale = 0.48 + CGFloat(ring) * 0.24
            func point(_ x: CGFloat, _ y: CGFloat) -> NSPoint {
                NSPoint(x: center.x + x * scale, y: center.y + y * scale)
            }
            let path = NSBezierPath()
            path.move(to: point(-65, -17))
            path.curve(to: point(-40, 19), controlPoint1: point(-75, 4), controlPoint2: point(-66, 20))
            path.curve(to: point(8, 35), controlPoint1: point(-16, 15), controlPoint2: point(-12, 37))
            path.curve(to: point(63, 4), controlPoint1: point(35, 34), controlPoint2: point(64, 23))
            path.curve(to: point(25, -28), controlPoint1: point(63, -16), controlPoint2: point(50, -30))
            path.curve(to: point(-65, -17), controlPoint1: point(0, -25), controlPoint2: point(-39, -49))
            path.close()
            path.lineWidth = 1
            path.stroke()
        }
        Palette.citron.setFill()
        NSBezierPath(ovalIn: NSRect(x: center.x - 5, y: center.y - 2, width: 7, height: 7)).fill()
    }
}

@MainActor
private func makeHero() -> NSView {
    let hero = Panel(fill: Palette.hero, radius: 18)
    let kicker = label("V E N T U R E   L O O P    /    F I E L D   K I T", size: 10,
                       weight: .semibold, color: Palette.citron)
    kicker.setAccessibilityLabel("Venture Loop field kit")
    let title = label("Field Cards", size: 44, weight: .bold, color: Palette.heroText)
    let subtitle = label("A pocket deck of sample nature observations.", size: 14, color: Palette.heroNote)
    let map = ContourMark()
    map.translatesAutoresizingMaskIntoConstraints = false
    map.setAccessibilityElement(false)
    [kicker, title, subtitle, map].forEach { hero.addSubview($0) }
    NSLayoutConstraint.activate([
        kicker.leadingAnchor.constraint(equalTo: hero.leadingAnchor, constant: 24),
        kicker.topAnchor.constraint(equalTo: hero.topAnchor, constant: 19),
        title.leadingAnchor.constraint(equalTo: kicker.leadingAnchor),
        title.topAnchor.constraint(equalTo: kicker.bottomAnchor, constant: 2),
        subtitle.leadingAnchor.constraint(equalTo: kicker.leadingAnchor),
        subtitle.topAnchor.constraint(equalTo: title.bottomAnchor, constant: 5),
        map.trailingAnchor.constraint(equalTo: hero.trailingAnchor, constant: -19),
        map.centerYAnchor.constraint(equalTo: hero.centerYAnchor),
        map.widthAnchor.constraint(equalToConstant: 174),
        map.heightAnchor.constraint(equalToConstant: 98),
    ])
    return hero
}

private final class CardRow: Panel {
    static let height: CGFloat = 86

    init(card: FieldCard) {
        super.init(fill: Palette.card, radius: 13, border: Palette.line)
        let tile = Panel(fill: Palette.moss, radius: 9)
        let number = label(card.number, size: 17, weight: .semibold)
        number.font = .monospacedDigitSystemFont(ofSize: 17, weight: .semibold)
        number.setAccessibilityLabel("Card \(card.id)")
        tile.addSubview(number)

        let title = label(card.title, size: 20, weight: .semibold)
        let note = label(card.note, size: 13, color: Palette.muted)
        title.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        note.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        let badge = Panel(fill: Palette.moss, radius: 10)
        let habitat = label(card.habitat, size: 11, weight: .semibold)
        badge.addSubview(habitat)
        [tile, title, note, badge].forEach { addSubview($0) }

        NSLayoutConstraint.activate([
            tile.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 15),
            tile.centerYAnchor.constraint(equalTo: centerYAnchor),
            tile.widthAnchor.constraint(equalToConstant: 47),
            tile.heightAnchor.constraint(equalToConstant: 46),
            number.centerXAnchor.constraint(equalTo: tile.centerXAnchor),
            number.centerYAnchor.constraint(equalTo: tile.centerYAnchor),
            title.leadingAnchor.constraint(equalTo: tile.trailingAnchor, constant: 14),
            title.topAnchor.constraint(equalTo: topAnchor, constant: 16),
            title.trailingAnchor.constraint(lessThanOrEqualTo: badge.leadingAnchor, constant: -12),
            note.leadingAnchor.constraint(equalTo: title.leadingAnchor),
            note.topAnchor.constraint(equalTo: title.bottomAnchor, constant: 6),
            note.trailingAnchor.constraint(lessThanOrEqualTo: trailingAnchor, constant: -15),
            badge.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -15),
            badge.centerYAnchor.constraint(equalTo: title.centerYAnchor),
            habitat.leadingAnchor.constraint(equalTo: badge.leadingAnchor, constant: 10),
            habitat.trailingAnchor.constraint(equalTo: badge.trailingAnchor, constant: -10),
            habitat.topAnchor.constraint(equalTo: badge.topAnchor, constant: 4),
            habitat.bottomAnchor.constraint(equalTo: badge.bottomAnchor, constant: -4),
        ])
    }
}

private final class ListDocument: NSView {
    override var isFlipped: Bool { true }
}

private final class CardList: NSScrollView {
    private let document = ListDocument()
    private var rows: [NSView] = []
    private var rowHeight = CardRow.height
    private let gap: CGFloat = 10

    init() {
        super.init(frame: .zero)
        translatesAutoresizingMaskIntoConstraints = false
        borderType = .noBorder
        drawsBackground = false
        hasVerticalScroller = true
        scrollerStyle = .overlay
        autohidesScrollers = true
        automaticallyAdjustsContentInsets = false
        documentView = document
        setAccessibilityLabel("Observation cards")
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("No nibs") }

    override func layout() {
        super.layout()
        positionRows()
    }

    func show(_ cards: [FieldCard]) {
        rows.forEach { $0.removeFromSuperview() }
        rowHeight = cards.isEmpty ? 111 : CardRow.height
        if cards.isEmpty {
            rows = [emptyState()]
        } else {
            rows = cards.map(CardRow.init(card:))
        }
        for row in rows {
            row.translatesAutoresizingMaskIntoConstraints = true
            document.addSubview(row)
        }
        positionRows()
        contentView.scroll(to: .zero)
        reflectScrolledClipView(contentView)
    }

    private func positionRows() {
        let width = contentView.bounds.width
        guard width > 0, !rows.isEmpty else { return }
        let height = CGFloat(rows.count) * (rowHeight + gap) - gap
        let size = NSSize(width: width, height: height)
        if document.frame.size != size { document.setFrameSize(size) }
        for (index, row) in rows.enumerated() {
            row.frame = NSRect(x: 0, y: CGFloat(index) * (rowHeight + gap),
                               width: width, height: rowHeight)
        }
    }

    private func emptyState() -> NSView {
        let panel = Panel(fill: Palette.card, radius: 13, border: Palette.line)
        let title = label("No matching cards", size: 18, weight: .semibold)
        let tip = label("Try a title, habitat, or note, such as “coast”.", size: 13, color: Palette.muted)
        panel.addSubview(title)
        panel.addSubview(tip)
        NSLayoutConstraint.activate([
            title.centerXAnchor.constraint(equalTo: panel.centerXAnchor),
            title.centerYAnchor.constraint(equalTo: panel.centerYAnchor, constant: 11),
            tip.centerXAnchor.constraint(equalTo: panel.centerXAnchor),
            tip.topAnchor.constraint(equalTo: title.bottomAnchor, constant: 5),
        ])
        return panel
    }
}

private final class DeckController: NSViewController, NSSearchFieldDelegate, NSMenuItemValidation {
    private var deck = CardDeck()
    private let list = CardList()
    private let count = label("", size: 12, weight: .semibold)
    private let status = label("Add one of three prepared samples.", size: 12, color: Palette.muted)
    let searchField = NSSearchField()
    private let addButton = NSButton()

    override func loadView() {
        let page = Panel(fill: Palette.paper, radius: 0)
        // The window sizes this root view; constraints lay out its children.
        page.translatesAutoresizingMaskIntoConstraints = true
        let hero = makeHero()
        searchField.translatesAutoresizingMaskIntoConstraints = false
        searchField.placeholderString = "Search titles, habitats, or notes"
        searchField.setAccessibilityLabel("Search field cards")
        searchField.controlSize = .large
        searchField.font = .systemFont(ofSize: 14)
        searchField.sendsWholeSearchString = true
        searchField.recentsAutosaveName = nil
        searchField.maximumRecents = 0
        searchField.delegate = self
        searchField.target = self
        searchField.action = #selector(refreshSearch(_:))

        addButton.translatesAutoresizingMaskIntoConstraints = false
        addButton.title = "Add Sample"
        addButton.bezelStyle = .rounded
        addButton.controlSize = .large
        addButton.image = NSImage(systemSymbolName: "plus", accessibilityDescription: nil)
        addButton.imagePosition = .imageLeading
        addButton.target = self
        addButton.action = #selector(addSample(_:))

        let logLabel = label("OBSERVATION LOG", size: 11, weight: .semibold, color: Palette.muted)
        let hints = label("⌘F Search    ·    ⌘N Add sample", size: 12, color: Palette.muted)
        hints.setAccessibilityLabel("Command F: Search. Command N: Add sample.")
        [hero, searchField, addButton, logLabel, count, list, status, hints].forEach { page.addSubview($0) }
        searchField.nextKeyView = addButton
        addButton.nextKeyView = searchField
        NSLayoutConstraint.activate([
            hero.topAnchor.constraint(equalTo: page.topAnchor, constant: 24),
            hero.leadingAnchor.constraint(equalTo: page.leadingAnchor, constant: 28),
            hero.trailingAnchor.constraint(equalTo: page.trailingAnchor, constant: -28),
            hero.heightAnchor.constraint(equalToConstant: 136),
            searchField.leadingAnchor.constraint(equalTo: hero.leadingAnchor),
            searchField.topAnchor.constraint(equalTo: hero.bottomAnchor, constant: 17),
            searchField.heightAnchor.constraint(equalToConstant: 34),
            addButton.leadingAnchor.constraint(equalTo: searchField.trailingAnchor, constant: 12),
            addButton.trailingAnchor.constraint(equalTo: hero.trailingAnchor),
            addButton.centerYAnchor.constraint(equalTo: searchField.centerYAnchor),
            addButton.widthAnchor.constraint(equalToConstant: 140),
            logLabel.topAnchor.constraint(equalTo: searchField.bottomAnchor, constant: 19),
            logLabel.leadingAnchor.constraint(equalTo: hero.leadingAnchor),
            count.centerYAnchor.constraint(equalTo: logLabel.centerYAnchor),
            count.trailingAnchor.constraint(equalTo: hero.trailingAnchor),
            list.topAnchor.constraint(equalTo: logLabel.bottomAnchor, constant: 10),
            list.leadingAnchor.constraint(equalTo: hero.leadingAnchor),
            list.trailingAnchor.constraint(equalTo: hero.trailingAnchor),
            list.bottomAnchor.constraint(equalTo: status.topAnchor, constant: -14),
            status.bottomAnchor.constraint(equalTo: page.bottomAnchor, constant: -15),
            status.leadingAnchor.constraint(equalTo: hero.leadingAnchor),
            hints.centerYAnchor.constraint(equalTo: status.centerYAnchor),
            hints.trailingAnchor.constraint(equalTo: hero.trailingAnchor),
            status.trailingAnchor.constraint(lessThanOrEqualTo: hints.leadingAnchor, constant: -10),
        ])
        view = page
        updateList()
    }

    func controlTextDidChange(_ notification: Notification) { updateList() }

    @objc func refreshSearch(_ sender: Any?) { updateList() }

    @objc func focusSearch(_ sender: Any?) { searchField.selectText(sender) }

    @objc func addSample(_ sender: Any?) {
        guard let added = deck.addSample() else { return }
        let suffix = deck.remainingSamples == 0 ? " · Sample deck complete" : ""
        status.stringValue = "Added \(added.title)\(suffix)"
        updateList()
    }

    func validateMenuItem(_ menuItem: NSMenuItem) -> Bool {
        if menuItem.action == #selector(addSample(_:)) { return deck.remainingSamples > 0 }
        return true
    }

    private func updateList() {
        let query = searchField.currentEditor()?.string ?? searchField.stringValue
        let matches = deck.search(query)
        let total = deck.cards.count
        count.stringValue = query.allSatisfy(\.isWhitespace)
            ? "\(total) cards" : "\(matches.count) of \(total) cards"
        addButton.isEnabled = deck.remainingSamples > 0
        list.show(matches)
    }
}

@MainActor
private final class FieldCardsDelegate: NSObject, NSApplicationDelegate {
    private let controller = DeckController()
    private var window: NSWindow?

    func applicationDidFinishLaunching(_ notification: Notification) {
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 820, height: 690),
                              styleMask: [.titled, .closable, .miniaturizable, .resizable],
                              backing: .buffered, defer: false)
        window.title = "Field Cards — Venture Loop Test"
        // Fixed light paper palette for the demo, including the native controls.
        window.appearance = NSAppearance(named: .aqua)
        window.isReleasedWhenClosed = false
        window.isRestorable = false
        window.contentViewController = controller
        window.contentMinSize = NSSize(width: 680, height: 530)
        window.setContentSize(NSSize(width: 820, height: 690))
        window.autorecalculatesKeyViewLoop = false
        window.initialFirstResponder = controller.searchField
        window.center()
        self.window = window
        window.makeKeyAndOrderFront(nil)
        NSApplication.shared.activate()
        window.makeFirstResponder(controller.searchField)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func makeMenu() -> NSMenu {
        let main = NSMenu()
        func submenu(_ name: String) -> NSMenu {
            let item = NSMenuItem(title: name, action: nil, keyEquivalent: "")
            let menu = NSMenu(title: name)
            main.addItem(item)
            item.submenu = menu
            return menu
        }
        let app = submenu("Field Cards")
        app.addItem(withTitle: "Quit Field Cards", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let edit = submenu("Edit")
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        let cards = submenu("Cards")
        cards.addItem(withTitle: "Add Sample", action: #selector(DeckController.addSample(_:)),
                      keyEquivalent: "n").target = controller
        cards.addItem(withTitle: "Find Cards", action: #selector(DeckController.focusSearch(_:)),
                      keyEquivalent: "f").target = controller
        return main
    }
}

@MainActor
func runFieldCards() {
    let app = NSApplication.shared
    let delegate = FieldCardsDelegate()
    app.setActivationPolicy(.regular)
    app.delegate = delegate
    app.mainMenu = delegate.makeMenu()
    withExtendedLifetime(delegate) { app.run() }
}
