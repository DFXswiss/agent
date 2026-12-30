import AppKit
import SwiftUI
import XCTest
@testable import MenuBar

@MainActor
final class GlassTests: XCTestCase {
    func testNearestFieldClampsBeyondBothEdgesAndChangesAtEachDivider() {
        for (width, count) in [(156, 2), (310, 3), (480, 4)] {
            func nearest(_ x: CGFloat) -> Int {
                GlassGeometry.nearestField(x: x, width: CGFloat(width), count: count)
            }
            XCTAssertEqual(nearest(-100), 0)
            XCTAssertEqual(nearest(0), 0)
            XCTAssertEqual(nearest(CGFloat(width)), count - 1)
            XCTAssertEqual(nearest(CGFloat(width + 100)), count - 1)
            for i in 1..<count {
                let divider = 2 + CGFloat(width - 4) * CGFloat(i) / CGFloat(count)
                XCTAssertEqual(nearest(divider - 0.01), i - 1)
                XCTAssertEqual(nearest(divider), i)
                XCTAssertEqual(nearest(divider + 0.01), i)
            }
        }
    }

    func testLensGrowsInwardAtEndFieldsAndStaysInsideHorizontalBounds() {
        for (width, count) in [(156, 2), (310, 3), (480, 4)] {
            let track = CGFloat(width)
            let field = (track - 4) / CGFloat(count)
            func lens(_ x: CGFloat) -> CGRect {
                GlassGeometry.lensFrame(center: x, width: track, count: count)
            }
            let middle = lens(track / 2)
            XCTAssertEqual(middle.midX, track / 2)
            XCTAssertEqual(middle.width, field + 24)
            XCTAssertEqual(middle.height, 50)
            XCTAssertEqual(middle.midY, 18)
            XCTAssertEqual(lens(2 + field / 2).minX, 0)
            XCTAssertEqual(lens(track - 2 - field / 2).maxX, track)
            for x in -20...(width + 20) {
                let frame = lens(CGFloat(x))
                XCTAssertGreaterThanOrEqual(frame.minX, 0)
                XCTAssertLessThanOrEqual(frame.maxX, track)
                XCTAssertEqual(frame.width, field + 24)
            }
        }
    }

    func testPressScaleAddsSixteenPointsAtOneHundredAndCapsAtTwenty() {
        XCTAssertEqual(GlassGeometry.pressScale(longerSide: 100), 1.16, accuracy: 0.0001)
        XCTAssertEqual(GlassGeometry.pressScale(longerSide: 20), 1.4, accuracy: 0.0001)
    }

    private func render(_ view: some View, scale: CGFloat = 1) throws -> CGContext {
        let renderer = ImageRenderer(content: view.background(.white))
        renderer.scale = scale
        let image = try XCTUnwrap(renderer.cgImage)
        let space = try XCTUnwrap(CGColorSpace(name: CGColorSpace.sRGB))
        let format = CGBitmapInfo.byteOrder32Big.rawValue | CGImageAlphaInfo.premultipliedLast.rawValue
        let context = try XCTUnwrap(CGContext(data: nil, width: image.width, height: image.height,
                                              bitsPerComponent: 8, bytesPerRow: image.width * 4,
                                              space: space, bitmapInfo: format))
        context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
        return context
    }

    private func pixel(_ bitmap: CGContext, x: Int, y: Int? = nil) throws -> NSColor {
        let row = try XCTUnwrap((0..<bitmap.height).firstIndex(of: y ?? bitmap.height / 2))
        let column = try XCTUnwrap((0..<bitmap.width).firstIndex(of: x))
        let bytes = try XCTUnwrap(bitmap.data).assumingMemoryBound(to: UInt8.self)
        let offset = row * bitmap.bytesPerRow + column * 4
        return NSColor(srgbRed: CGFloat(bytes[offset]) / 255, green: CGFloat(bytes[offset + 1]) / 255,
                       blue: CGFloat(bytes[offset + 2]) / 255, alpha: 1)
    }

    func testSwitchRendersBlueAndGrayTracksWithWhiteKnobAtSelectedEnd() throws {
        for isOn in [false, true] {
            let image = try render(Toggle("Test", isOn: .constant(isOn)).labelsHidden()
                .toggleStyle(GlassToggleStyle()))
            XCTAssertEqual(image.width, 52)
            XCTAssertEqual(image.height, 40)
            let track = try pixel(image, x: isOn ? 16 : 36)
            XCTAssertEqual(track.redComponent, isOn ? 30.0 / 255 : 154.0 / 255, accuracy: 0.035)
            XCTAssertEqual(track.greenComponent, isOn ? 110.0 / 255 : 165.0 / 255, accuracy: 0.035)
            XCTAssertEqual(track.blueComponent, isOn ? 247.0 / 255 : 184.0 / 255, accuracy: 0.035)
            let knob = try pixel(image, x: isOn ? 36 : 16)
            XCTAssertGreaterThan(min(knob.redComponent, knob.greenComponent, knob.blueComponent), 0.96)
        }
    }

    func testSegmentRendersWhiteDropOnlyUnderSelectedFieldAtHeight36() throws {
        for selected in 0..<3 {
            let segment = GlassSegment(label: "Provider", options: [(0, "A"), (1, "B"), (2, "C")],
                                           selection: .constant(selected))
            let image = try render(segment.frame(width: 310))
            XCTAssertEqual(image.width, 310)
            XCTAssertEqual(image.height, 36)
            for field in 0..<3 {
                let sample = try pixel(image, x: 24 + field * 102)
                if field == selected {
                    XCTAssertGreaterThan(sample.redComponent, 0.98)
                } else {
                    XCTAssertLessThan(sample.redComponent, 0.97)
                }
            }
        }
    }

    private var paddedField: some View {
        Color.clear.frame(width: 140).glassField().padding(24)
    }

    func testGlassCapsuleShadowFallsDownward() throws {
        let image = try render(paddedField)
        let above = try pixel(image, x: image.width / 2, y: 24 - 5)
        let below = try pixel(image, x: image.width / 2, y: image.height - 24 + 5)
        XCTAssertLessThan(below.redComponent, above.redComponent)
        XCTAssertLessThan(below.greenComponent, above.greenComponent)
        XCTAssertLessThan(below.blueComponent, above.blueComponent)
    }

    func testCapsuleRimHasNoStepAtMidHeight() throws {
        let image = try render(paddedField, scale: 2)
        let middle = image.height / 2
        for y in (middle - 2)...middle {
            let a = try pixel(image, x: 24 * 2, y: y)
            let b = try pixel(image, x: 24 * 2, y: y + 1)
            XCTAssertLessThan(abs(a.redComponent - b.redComponent), 0.03)
            XCTAssertLessThan(abs(a.greenComponent - b.greenComponent), 0.03)
            XCTAssertLessThan(abs(a.blueComponent - b.blueComponent), 0.03)
        }
    }
}
