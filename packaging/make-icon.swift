import AppKit

// Draw a curved canopy over an audio waveform. Render the entire icon set at build time.
let output = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
func drawIcon(_ pixels: Int, _ file: String) throws {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels,
                               bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                               colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    let ctx = NSGraphicsContext(bitmapImageRep: rep)!
    NSGraphicsContext.current = ctx
    let canvas = ctx.cgContext
    let ratio = CGFloat(pixels) / 1024
    canvas.scaleBy(x: ratio, y: ratio)
    let plate = NSBezierPath(roundedRect: NSRect(x: 76,y: 76,width: 872,height: 872),
                             xRadius: 202,yRadius: 202)
    NSGradient(starting: NSColor(srgbRed: 0.13,green: 0.20,blue: 0.25,alpha: 1),
               ending: NSColor(srgbRed: 0.025,green: 0.065,blue: 0.11,alpha: 1))!
        .draw(in: plate, angle: -75)
    canvas.setStrokeColor(NSColor(srgbRed: 0.47,green: 0.96,blue: 0.80,alpha: 1).cgColor)
    canvas.setLineWidth(48)
    canvas.setLineCap(.round)
    canvas.move(to: CGPoint(x: 237,y: 540))
    canvas.addCurve(to: CGPoint(x: 787,y: 540), control1: CGPoint(x: 294,y: 845),
                    control2: CGPoint(x: 730,y: 845))
    canvas.strokePath()
    for (i,height) in [64,184,328,220,104].enumerated() {
        let x = 316 + CGFloat(i) * 98
        let h = CGFloat(height)
        canvas.move(to: CGPoint(x: x,y: 440-h/2))
        canvas.addLine(to: CGPoint(x: x,y: 440+h/2))
        canvas.strokePath()
    }
    NSGraphicsContext.restoreGraphicsState()
    try rep.representation(using: .png, properties: [:])!.write(to: output.appendingPathComponent(file))
}
for size in [16,32,128,256,512] {
    try drawIcon(size,"icon_\(size)x\(size).png")
    try drawIcon(size*2,"icon_\(size)x\(size)@2x.png")
}
