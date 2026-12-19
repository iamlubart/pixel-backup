import AVFoundation
import AppKit
let a = CommandLine.arguments
guard a.count >= 3 else { exit(2) }
let asset = AVURLAsset(url: URL(fileURLWithPath: a[1]))
let g = AVAssetImageGenerator(asset: asset)
g.appliesPreferredTrackTransform = true
g.maximumSize = CGSize(width: 900, height: 900)
let secs = CMTimeGetSeconds(asset.duration)
let t = CMTimeMakeWithSeconds(min(secs.isFinite ? secs * 0.3 : 0, 10), preferredTimescale: 600)
guard let img = try? g.copyCGImage(at: t, actualTime: nil) else { exit(1) }
let rep = NSBitmapImageRep(cgImage: img)
guard let d = rep.representation(using: .jpeg, properties: [.compressionFactor: 0.85]) else { exit(1) }
try? d.write(to: URL(fileURLWithPath: a[2]))
