import Darwin
import Foundation

let args = Array(CommandLine.arguments.dropFirst())
if args == ["--self-test"] {
    // Exit on this branch without creating NSApplication or any AppKit objects.
    let report = testDeck()
    do {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        let bytes = try encoder.encode(report)
        FileHandle.standardOutput.write(bytes + Data([0x0a]))
        exit(report.ok ? 0 : 1)
    } catch {
        print(#"{"ok":false,"checks":[],"failed":["encode-test-result"]}"#)
        exit(1)
    }
}

guard args.isEmpty else {
    FileHandle.standardError.write(Data("Usage: FieldCards [--self-test]\n".utf8))
    exit(64)
}
runFieldCards()
