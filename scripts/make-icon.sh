#!/bin/bash
# アプリアイコン Support/AppIcon.icns を生成する。
# Swift (AppKit/CoreGraphics、追加依存なし) で 2x2 分割モチーフを各サイズ分ベクター描画し、
# iconset を経由して iconutil で .icns にまとめる。デザインを変えるときは下の Swift 部分を
# 編集して再実行すればよい (生成物はリポジトリにコミット済み)。
# 使い方: scripts/make-icon.sh
# 依存: Xcode コマンドラインツール (swift, iconutil)
set -euo pipefail
cd "$(dirname "$0")/.."

OUTPUT="Support/AppIcon.icns"
ICONSET="AppIcon.iconset"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/multimuse-icon.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

cat > "$WORK/MakeIcon.swift" <<'SWIFT'
import AppKit
import ImageIO

// 2x2 分割モチーフのアプリアイコン。macOS のアイコングリッド (1024px キャンバス、
// 周囲に約 10% の余白) に沿い、角丸スクエアの濃色背景の上に 4 色の角丸ペインを敷く。
// 使い方: swift MakeIcon.swift <出力ディレクトリ (.iconset)>
// 座標系は CoreGraphics 既定 (左下原点・y 上向き)。

func srgb(_ hex: UInt32, alpha: CGFloat = 1) -> CGColor {
    CGColor(colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!, components: [
        CGFloat((hex >> 16) & 0xff) / 255,
        CGFloat((hex >> 8) & 0xff) / 255,
        CGFloat(hex & 0xff) / 255,
        alpha,
    ])!
}

struct PaneStyle {
    let top: CGColor
    let bottom: CGColor
}

// ペインの色。上から 1号(左上) / 2号(右上) / 3号(左下) / 4号(右下)。
func paneStyles() -> [PaneStyle] {
    [
        PaneStyle(top: srgb(0xFF7E5F), bottom: srgb(0xF0523C)),  // コーラル
        PaneStyle(top: srgb(0xFFC94A), bottom: srgb(0xF59F0A)),  // アンバー
        PaneStyle(top: srgb(0x3FE08E), bottom: srgb(0x1DB56D)),  // グリーン
        PaneStyle(top: srgb(0x63A1FF), bottom: srgb(0x2F6BEA)),  // ブルー
    ]
}

struct Layout {
    let square: CGRect    // 角丸スクエア (余白を除いた領域)
    let corner: CGFloat   // スクエアの角丸半径
    let pane: CGFloat     // ペインの一辺
    let paneCorner: CGFloat
    let gap: CGFloat      // ペイン間の隙間
    let detail: Bool      // つや・外縁ハイライト (小サイズでは省略)
    let shadow: Bool      // ドロップシャドウ (余白の中に収まる範囲)
}

func layout(px: Int) -> Layout {
    let size = CGFloat(px)
    let small = px <= 32
    // 小サイズは Apple のテンプレートに合わせて余白を 6.25% に詰め、隙間を広めに取る。
    let margin = small ? (size * 0.0625).rounded() : size * 0.10
    let side = size - margin * 2
    let gap = small ? max(1, (side * 0.08).rounded()) : side * 0.055
    let pad = side * 0.17
    let pane = (side - pad * 2 - gap) / 2
    return Layout(
        square: CGRect(x: margin, y: margin, width: side, height: side),
        corner: side * 0.225,
        pane: pane,
        paneCorner: pane * 0.21,
        gap: gap,
        detail: px >= 64,
        shadow: px >= 128
    )
}

func paneRect(_ l: Layout, col: Int, row: Int) -> CGRect {
    let pad = (l.square.width - l.pane * 2 - l.gap) / 2
    return CGRect(
        x: l.square.minX + pad + CGFloat(col) * (l.pane + l.gap),
        y: l.square.minY + pad + CGFloat(row) * (l.pane + l.gap),
        width: l.pane,
        height: l.pane
    )
}

func gradient(_ space: CGColorSpace, _ top: CGColor, _ bottom: CGColor) -> CGGradient {
    CGGradient(colorsSpace: space, colors: [top, bottom] as CFArray, locations: [0, 1])!
}

/// 上から下へのグラデーションを rect に塗る (end に達するまで)。
func fillVertically(_ ctx: CGContext, _ g: CGGradient, from maxY: CGFloat, to minY: CGFloat) {
    ctx.drawLinearGradient(g, start: CGPoint(x: 0, y: maxY), end: CGPoint(x: 0, y: minY), options: [])
}

func render(px: Int) -> CGImage {
    let space = CGColorSpace(name: CGColorSpace.sRGB)!
    let ctx = CGContext(
        data: nil, width: px, height: px, bitsPerComponent: 8, bytesPerRow: 0,
        space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
    )!
    ctx.interpolationQuality = .high

    let l = layout(px: px)
    let side = l.square.width
    let square = CGPath(roundedRect: l.square, cornerWidth: l.corner, cornerHeight: l.corner, transform: nil)

    if l.shadow {
        ctx.saveGState()
        ctx.setShadow(offset: CGSize(width: 0, height: -side * 0.012), blur: side * 0.035,
                      color: srgb(0x000000, alpha: 0.35))
        ctx.setFillColor(srgb(0x000000))
        ctx.addPath(square)
        ctx.fillPath()
        ctx.restoreGState()
    }

    // 濃色背景。装飾は角丸スクエアにクリップする。
    ctx.saveGState()
    ctx.addPath(square)
    ctx.clip()
    fillVertically(ctx, gradient(space, srgb(0x2B3247), srgb(0x11141D)), from: l.square.maxY, to: l.square.minY)
    if l.detail {
        fillVertically(ctx, gradient(space, srgb(0xFFFFFF, alpha: 0.10), srgb(0xFFFFFF, alpha: 0)),
                       from: l.square.maxY, to: l.square.midY)
    }

    // 4 ペイン (それぞれ上明るめのグラデーション + 上側のつや)。
    for (i, style) in paneStyles().enumerated() {
        let col = i % 2
        let row = i < 2 ? 1 : 0  // 1号・2号 が上段
        let rect = paneRect(l, col: col, row: row)
        ctx.saveGState()
        ctx.addPath(CGPath(roundedRect: rect, cornerWidth: l.paneCorner, cornerHeight: l.paneCorner, transform: nil))
        ctx.clip()
        fillVertically(ctx, gradient(space, style.top, style.bottom), from: rect.maxY, to: rect.minY)
        if l.detail {
            fillVertically(ctx, gradient(space, srgb(0xFFFFFF, alpha: 0.22), srgb(0xFFFFFF, alpha: 0)),
                           from: rect.maxY, to: rect.maxY - rect.height * 0.5)
        }
        ctx.restoreGState()
    }
    ctx.restoreGState()

    // 外縁のハイライト (暗い背景でも輪郭がわかるように)。
    if l.detail {
        ctx.saveGState()
        ctx.addPath(square)
        ctx.clip()
        ctx.addPath(square)
        ctx.setStrokeColor(srgb(0xFFFFFF, alpha: 0.10))
        ctx.setLineWidth(max(1, side / 512) * 2)
        ctx.strokePath()
        ctx.restoreGState()
    }

    return ctx.makeImage()!
}

func writePNG(_ image: CGImage, to url: URL) throws {
    guard let dest = CGImageDestinationCreateWithURL(url as CFURL, "public.png" as CFString, 1, nil) else {
        throw NSError(domain: "MakeIcon", code: 1, userInfo: [NSLocalizedDescriptionKey: "PNG 出力先を作成できません: \(url.path)"])
    }
    CGImageDestinationAddImage(dest, image, nil)
    guard CGImageDestinationFinalize(dest) else {
        throw NSError(domain: "MakeIcon", code: 2, userInfo: [NSLocalizedDescriptionKey: "PNG の書き出しに失敗: \(url.path)"])
    }
}

func main() throws {
    let args = CommandLine.arguments
    guard args.count == 2 else {
        FileHandle.standardError.write("usage: swift MakeIcon.swift <output .iconset directory>\n".data(using: .utf8)!)
        exit(2)
    }
    let outDir = URL(fileURLWithPath: args[1], isDirectory: true)
    try FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)

    // iconutil が .icns に必要とする標準的な 10 サイズ。
    let icons: [(name: String, px: Int)] = [
        ("icon_16x16", 16), ("icon_16x16@2x", 32),
        ("icon_32x32", 32), ("icon_32x32@2x", 64),
        ("icon_128x128", 128), ("icon_128x128@2x", 256),
        ("icon_256x256", 256), ("icon_256x256@2x", 512),
        ("icon_512x512", 512), ("icon_512x512@2x", 1024),
    ]
    for icon in icons {
        try writePNG(render(px: icon.px), to: outDir.appendingPathComponent("\(icon.name).png"))
    }
    print("rendered \(icons.count) PNGs -> \(outDir.path)")
}

try main()
SWIFT

echo "== render iconset =="
swift "$WORK/MakeIcon.swift" "$WORK/$ICONSET"

echo "== iconutil -> $OUTPUT =="
iconutil -c icns "$WORK/$ICONSET" -o "$WORK/AppIcon.icns"
mv -f "$WORK/AppIcon.icns" "$OUTPUT"
echo "Icon: $OUTPUT ($(wc -c < "$OUTPUT" | tr -d ' ') bytes)"
