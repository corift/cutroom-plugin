import Foundation
import Vision
import AppKit

var found: [String] = []
for file in CommandLine.arguments.dropFirst() {
    guard let image = NSImage(contentsOfFile: file),
          let picture = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
        found.append("null")
        continue
    }
    let request = VNDetectFaceRectanglesRequest()
    try? VNImageRequestHandler(cgImage: picture, options: [:]).perform([request])
    let faces = (request.results ?? []).sorted { $0.boundingBox.width * $0.boundingBox.height > $1.boundingBox.width * $1.boundingBox.height }
    if let face = faces.first {
        let box = face.boundingBox
        found.append(String(format: "[%.4f,%.4f,%.4f,%.4f]", box.midX, 1 - box.midY, box.width, box.height))
    } else {
        found.append("null")
    }
}
print("[" + found.joined(separator: ",") + "]")
