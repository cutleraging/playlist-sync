import AppKit
import Foundation

private let canvas = 1024.0

private func color(_ red: Double, _ green: Double, _ blue: Double, _ alpha: Double = 1) -> NSColor {
    NSColor(calibratedRed: red, green: green, blue: blue, alpha: alpha)
}

private func point(_ x: Double, _ yFromTop: Double) -> NSPoint {
    NSPoint(x: x, y: canvas - yFromTop)
}

private func drawIcon(to outputPath: String) throws {
    guard let bitmap = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: Int(canvas),
        pixelsHigh: Int(canvas),
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ), let context = NSGraphicsContext(bitmapImageRep: bitmap) else {
        throw NSError(domain: "PlaylistSyncIcon", code: 1, userInfo: [NSLocalizedDescriptionKey: "Could not create the app icon bitmap."])
    }

    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = context
    context.imageInterpolation = NSImageInterpolation.high

    let bounds = NSRect(x: 0, y: 0, width: canvas, height: canvas)
    NSColor.clear.setFill()
    bounds.fill(using: .copy)
    let shell = NSBezierPath(roundedRect: bounds, xRadius: 226, yRadius: 226)
    NSGradient(colors: [color(0.14, 0.16, 0.18), color(0.035, 0.04, 0.045)])?.draw(in: shell, angle: 135)
    color(0.20, 0.22, 0.25).setStroke()
    shell.lineWidth = 8
    shell.stroke()

    let glow = NSGradient(colors: [color(0.09, 0.47, 0.82, 0.22), color(0.09, 0.47, 0.82, 0)])
    let glowCenter = point(512, 494)
    glow?.draw(fromCenter: glowCenter, radius: 0, toCenter: glowCenter, radius: 385, options: [.drawsAfterEndingLocation])

    // A compact waveform flowing into a download tray. Broad strokes remain
    // legible at Dock sizes; the icon has no text or thin decorative details.
    let blue = color(0.19, 0.57, 0.99)
    let ice = color(0.65, 0.88, 1.0)
    let heights: [Double] = [112, 218, 382, 276, 156]
    for (index, height) in heights.enumerated() {
        let x = 220.0 + Double(index) * 70
        let bar = NSBezierPath(roundedRect: NSRect(x: x, y: canvas - 478 - height / 2,
                                                   width: 42, height: height), xRadius: 21, yRadius: 21)
        NSGradient(colors: [ice, blue])?.draw(in: bar, angle: -90)
    }
    let download = NSBezierPath()
    download.move(to: point(716, 310))
    download.line(to: point(716, 598))
    download.move(to: point(638, 521))
    download.line(to: point(716, 599))
    download.line(to: point(794, 521))
    download.lineWidth = 48
    download.lineCapStyle = .round
    download.lineJoinStyle = .round
    ice.setStroke()
    download.stroke()

    let tray = NSBezierPath()
    tray.move(to: point(226, 677))
    tray.line(to: point(226, 713))
    tray.curve(to: point(258, 745), controlPoint1: point(226, 734), controlPoint2: point(237, 745))
    tray.line(to: point(766, 745))
    tray.curve(to: point(798, 713), controlPoint1: point(787, 745), controlPoint2: point(798, 734))
    tray.line(to: point(798, 677))
    tray.lineWidth = 42
    tray.lineCapStyle = .round
    blue.setStroke()
    tray.stroke()

    NSGraphicsContext.restoreGraphicsState()
    guard let png = bitmap.representation(using: NSBitmapImageRep.FileType.png, properties: [:]) else {
        throw NSError(domain: "PlaylistSyncIcon", code: 2, userInfo: [NSLocalizedDescriptionKey: "Could not encode the app icon as PNG."])
    }
    try png.write(to: URL(fileURLWithPath: outputPath), options: Data.WritingOptions.atomic)
}

private func drawSmallIcon(to outputPath: String, size: Int) throws {
    guard [16, 32, 64].contains(size), let bitmap = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size,
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
        colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0),
        let context = NSGraphicsContext(bitmapImageRep: bitmap) else {
        throw NSError(domain: "PlaylistSyncIcon", code: 3)
    }
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = context
    NSColor.clear.setFill()
    NSRect(x: 0, y: 0, width: size, height: size).fill(using: .copy)
    context.cgContext.scaleBy(x: CGFloat(size) / 16, y: CGFloat(size) / 16)
    color(0.055, 0.09, 0.15).setFill()
    NSBezierPath(roundedRect: NSRect(x: 0.5, y: 0.5, width: 15, height: 15), xRadius: 3.5, yRadius: 3.5).fill()
    color(0.24, 0.66, 1).setFill()
    for (x, y, height) in [(3.0, 6.0, 3.0), (5.5, 4.5, 6.0), (8.0, 6.0, 3.0)] {
        NSBezierPath(roundedRect: NSRect(x: x, y: y, width: 1.5, height: height), xRadius: 0.75, yRadius: 0.75).fill()
    }
    let arrow = NSBezierPath()
    arrow.move(to: NSPoint(x: 11.5, y: 11.5)); arrow.line(to: NSPoint(x: 11.5, y: 6.5))
    arrow.move(to: NSPoint(x: 9.75, y: 8.25)); arrow.line(to: NSPoint(x: 11.5, y: 6.5)); arrow.line(to: NSPoint(x: 13.25, y: 8.25))
    arrow.lineWidth = 1.5; arrow.lineCapStyle = .round; arrow.lineJoinStyle = .round
    color(0.83, 0.95, 1).setStroke(); arrow.stroke()
    let tray = NSBezierPath()
    tray.move(to: NSPoint(x: 3.5, y: 4)); tray.line(to: NSPoint(x: 3.5, y: 3))
    tray.line(to: NSPoint(x: 12.5, y: 3)); tray.line(to: NSPoint(x: 12.5, y: 4))
    tray.lineWidth = 1.25; tray.lineCapStyle = .round; tray.lineJoinStyle = .round
    color(0.24, 0.66, 1).setStroke(); tray.stroke()
    NSGraphicsContext.restoreGraphicsState()
    guard let data = bitmap.representation(using: .png, properties: [:]) else { throw NSError(domain: "PlaylistSyncIcon", code: 4) }
    try data.write(to: URL(fileURLWithPath: outputPath), options: .atomic)
}

guard CommandLine.arguments.count == 2 || (CommandLine.arguments.count == 4 && CommandLine.arguments[1] == "--small") else {
    fputs("Usage: PlaylistSyncAppIcon.swift OUTPUT.png\n", stderr)
    exit(2)
}

do {
    if CommandLine.arguments.count == 4 {
        try drawSmallIcon(to: CommandLine.arguments[3], size: Int(CommandLine.arguments[2]) ?? 0)
    } else { try drawIcon(to: CommandLine.arguments[1]) }
} catch {
    fputs("Could not generate the Playlist Sync app icon: \(error.localizedDescription)\n", stderr)
    exit(1)
}
