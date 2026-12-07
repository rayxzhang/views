import AppKit
import Foundation

let arguments = Array(CommandLine.arguments.dropFirst())
let pasteboard = NSPasteboard.general

switch arguments.first {
case "read":
    let options: [NSPasteboard.ReadingOptionKey: Any] = [.urlReadingFileURLsOnly: true]
    let objects = pasteboard.readObjects(forClasses: [NSURL.self], options: options) ?? []
    let paths = objects.compactMap { ($0 as? URL)?.path }
    let data = try JSONSerialization.data(withJSONObject: [
        "sequence": pasteboard.changeCount, "paths": paths,
        "text": pasteboard.string(forType: .string) ?? "",
        "app": NSWorkspace.shared.frontmostApplication?.processIdentifier ?? 0,
    ])
    FileHandle.standardOutput.write(data)
case "write":
    let files = arguments.dropFirst().map { URL(fileURLWithPath: $0) as NSURL }
    guard !files.isEmpty else { exit(2) }
    pasteboard.clearContents()
    guard pasteboard.writeObjects(files) else { exit(1) }
case "writetext":
    let input = String(data: FileHandle.standardInput.readDataToEndOfFile(), encoding: .utf8) ?? ""
    guard !input.isEmpty else { exit(2) }
    pasteboard.clearContents()
    guard pasteboard.setString(input, forType: .string) else { exit(1) }
default:
    exit(2)
}
