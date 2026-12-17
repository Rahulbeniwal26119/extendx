// extendx-mac: ExtendX's native helper on macOS. build.sh builds it; extendx_mac.py runs it.
//
//   extendx-mac display --width W --height H --fps F [--max SIDE] [--name NAME]
//       Adds a virtual display of W x H pixels, HiDPI (it looks like W/2 x H/2, so text is
//       sharp and a normal size on a tablet), until stdin closes. Prints one JSON line when
//       ready: {"id", "width", "height"}, and again after each stdin line "size W H F", which
//       resizes it in place, so the windows on it stay there. SIDE: the longest side any size
//       may have (default: the first size's).
//   extendx-mac capture [--cursor] [--source pattern] [--display ID --width W --height H
//                       --fps F --bitrate KBPS [--fit]]
//       Streams a display as H.264 on stdout, in the message format of the Linux helper
//       (host/capture/extendx-capture.c): u8 type, u32 length (little-endian), payload.
//         1 VIDEO u8 flags (1 = keyframe), u64 pts_us, Annex B data
//         2 CURSOR i32 x, i32 y, u8 visible   3 SPRITE i32 hot_x, i32 hot_y, u32 w, u32 h, RGBA
//         4 FORMAT u32 w, u32 h               5 STATS u32 frames captured, encoded, cursor moves
//         6 SOURCE u32 w, u32 h (fit: the display's own pixels)
//       stdin lines: "stream DISPLAY W H FPS KBPS FIT" (re)starts streaming, the options
//       above do the same at start; "key" = a keyframe now. EOF = exit.
//       FIT 1: W x H is a box the display is scaled down into, keeping its shape (mirroring);
//       0: the picture is W x H. --cursor: the pointer is left out of the picture and sent as
//       CURSOR/SPRITE, so the device draws it at its own frame rate. --source pattern: a
//       moving test picture instead of the screen.
//   extendx-mac audio
//       The Mac's sound as raw PCM s16le 48 kHz stereo on stdout (macOS 14.2+). The Mac's own
//       output is muted while it is read, and comes back when this exits (stdin EOF).
import AppKit
import AVFoundation
import CoreAudio
import CoreMedia
import Foundation
import ScreenCaptureKit
import VideoToolbox

// MARK: - plumbing

func log(_ text: String) {
    FileHandle.standardError.write(Data(("extendx-mac: " + text + "\n").utf8))
}

func fail(_ text: String, _ code: Int32) -> Never {
    log(text)
    exit(code)
}

let outLock = NSLock()

func writeAll(_ data: Data) {
    data.withUnsafeBytes { (raw: UnsafeRawBufferPointer) in
        guard var p = raw.baseAddress else { return }
        var left = raw.count
        while left > 0 {
            let n = write(STDOUT_FILENO, p, left)
            if n < 0 {
                if errno == EINTR { continue }
                exit(0)   // the host went away
            }
            p += n
            left -= n
        }
    }
}

func le<T: FixedWidthInteger>(_ v: T) -> Data { withUnsafeBytes(of: v.littleEndian) { Data($0) } }

let MSG_VIDEO: UInt8 = 1, MSG_CURSOR: UInt8 = 2, MSG_SPRITE: UInt8 = 3, MSG_FORMAT: UInt8 = 4
let MSG_STATS: UInt8 = 5, MSG_SOURCE: UInt8 = 6

func emit(_ type: UInt8, _ parts: Data...) {
    let header = Data([type]) + le(UInt32(parts.reduce(0) { $0 + $1.count }))
    outLock.lock()
    writeAll(header)
    for part in parts { writeAll(part) }
    outLock.unlock()
}

func options(_ args: ArraySlice<String>) -> [String: String] {
    var out: [String: String] = [:]
    var i = args.startIndex
    while i < args.endIndex {
        let key = args[i]
        i = args.index(after: i)
        guard key.hasPrefix("--") else { continue }
        if i < args.endIndex, !args[i].hasPrefix("--") {
            out[String(key.dropFirst(2))] = args[i]
            i = args.index(after: i)
        } else {
            out[String(key.dropFirst(2))] = "1"
        }
    }
    return out
}

let opts = options(CommandLine.arguments.dropFirst(2))

func number(_ key: String, _ fallback: Int) -> Int { opts[key].flatMap { Int($0) } ?? fallback }

/// stdin from the host, on its own thread. EOF means the host is done with us.
func readStdin(_ handle: @escaping (Data) -> Void) {
    Thread.detachNewThread {
        while true {
            let data = FileHandle.standardInput.availableData
            if data.isEmpty { exit(0) }
            handle(data)
        }
    }
}

func nowSeconds() -> Double { CMClockGetTime(CMClockGetHostTimeClock()).seconds }

// MARK: - display

final class VirtualDisplay {
    private var display: CGVirtualDisplay?
    private var side = 0
    private let queue = DispatchQueue(label: "extendx.display")
    private let name = opts["name"].map { "ExtendX: \($0)" } ?? "ExtendX"

    func show(_ w: Int, _ h: Int, _ fps: Int) {
        guard w >= 320, h >= 200, w % 2 == 0, h % 2 == 0 else { fail("unusable size \(w)x\(h)", 2) }
        if display == nil { create(w, h) }
        guard let display else { fail("macOS did not add a display", 3) }
        guard max(w, h) <= side else { fail("\(w)x\(h) is larger than --max \(side)", 2) }
        let settings = CGVirtualDisplaySettings()
        settings.hiDPI = 1
        let hz = Double(fps)
        // With hiDPI, a mode of half the pixels is offered at 2x: W x H real pixels.
        settings.modes = [CGVirtualDisplayMode(width: UInt32(w / 2), height: UInt32(h / 2), refreshRate: hz),
                          CGVirtualDisplayMode(width: UInt32(w), height: UInt32(h), refreshRate: hz)]
        guard display.apply(settings) else { fail("macOS refused a \(w)x\(h) display", 3) }
        let id = display.displayID
        if !useHiDPIMode(id, w, h, hz) { log("no \(w)x\(h) mode yet; macOS chose one") }
        let line = "{\"id\": \(id), \"width\": \(w), \"height\": \(h)}\n"
        FileHandle.standardOutput.write(Data(line.utf8))
    }

    private func create(_ w: Int, _ h: Int) {
        // A second display in one process gets no modes from macOS, so this one must be big
        // enough for every size asked for later, in both orientations.
        side = max(w, h, number("max", 0))
        let desc = CGVirtualDisplayDescriptor()
        desc.queue = queue
        desc.name = name
        desc.maxPixelsWide = UInt32(side)
        desc.maxPixelsHigh = UInt32(side)
        // A tablet's ~220 pixels per inch; macOS sizes its defaults from this.
        desc.sizeInMillimeters = CGSize(width: Double(w) / 220 * 25.4, height: Double(h) / 220 * 25.4)
        // Fixed ids: macOS remembers where this display sits in the arrangement.
        desc.vendorID = 0x1209
        desc.productID = 0xE7E1
        desc.serialNum = 1
        desc.terminationHandler = { _, _ in fail("macOS removed the display", 3) }
        display = CGVirtualDisplay(descriptor: desc)
    }

    /// The mode that maps one picture pixel to one display pixel: at 2x, or at 1x for sizes
    /// too small for macOS to offer at 2x.
    private func useHiDPIMode(_ id: CGDirectDisplayID, _ w: Int, _ h: Int, _ hz: Double) -> Bool {
        let all = [kCGDisplayShowDuplicateLowResolutionModes: kCFBooleanTrue] as CFDictionary
        for attempt in 0..<60 {   // the modes appear a moment after the settings
            let modes = (CGDisplayCopyAllDisplayModes(id, all) as? [CGDisplayMode] ?? [])
                .filter { $0.pixelWidth == w && $0.pixelHeight == h && $0.isUsableForDesktopGUI() }
                .sorted { ($0.width == w / 2 ? 0 : 1, abs($0.refreshRate - hz)) < ($1.width == w / 2 ? 0 : 1, abs($1.refreshRate - hz)) }
            let current = CGDisplayCopyDisplayMode(id)
            let exact = current.map { $0.pixelWidth == w && $0.pixelHeight == h } ?? false
            if let mode = modes.first, mode.width == w / 2 || attempt >= 10 {
                if exact, let current, current.width == mode.width, abs(current.refreshRate - mode.refreshRate) < 1 {
                    return true
                }
                var config: CGDisplayConfigRef?
                guard CGBeginDisplayConfiguration(&config) == .success else { return false }
                CGConfigureDisplayWithDisplayMode(config, id, mode, nil)
                return CGCompleteDisplayConfiguration(config, .forSession) == .success
            }
            if exact && attempt >= 10 { return true }   // macOS's own choice fits pixel for pixel
            usleep(50_000)
        }
        return false
    }
}

func runDisplay() -> Never {
    let display = VirtualDisplay()
    DispatchQueue.main.async {
        display.show(number("width", 1920), number("height", 1080), number("fps", 60))
    }
    var pending = ""
    readStdin { data in
        pending += String(decoding: data, as: UTF8.self)
        while let end = pending.firstIndex(of: "\n") {
            let words = pending[..<end].split(separator: " ").map(String.init)
            pending.removeSubrange(...end)
            if words.count == 4, words[0] == "size", let w = Int(words[1]), let h = Int(words[2]),
               let fps = Int(words[3]) {
                DispatchQueue.main.async { display.show(w, h, fps) }
            }
        }
    }
    dispatchMain()
}

// MARK: - encoder

/// VideoToolbox H.264 (the Mac's hardware encoder), tuned for a screen: real time, no frame
/// reordering, low-latency rate control, colours tagged so the device shows them right.
final class Encoder {
    private let session: VTCompressionSession
    private(set) var encoded: UInt32 = 0

    init(width: Int, height: Int, fps: Int, kbps: Int) {
        var made: VTCompressionSession?
        func create(_ spec: CFDictionary?) -> OSStatus {
            VTCompressionSessionCreate(
                allocator: nil, width: Int32(width), height: Int32(height),
                codecType: kCMVideoCodecType_H264, encoderSpecification: spec,
                imageBufferAttributes: nil, compressedDataAllocator: nil, outputCallback: nil,
                refcon: nil, compressionSessionOut: &made)
        }
        var status = create([kVTVideoEncoderSpecification_EnableLowLatencyRateControl: kCFBooleanTrue] as CFDictionary)
        if status != noErr && opts["source"] == "pattern" {
            // A virtual test machine may have only the software encoder.
            log("low-latency H.264 unavailable (\(status)), using the default encoder for the test pattern")
            status = create(nil)
        }
        guard status == noErr, let made else { fail("no H.264 encoder (\(status))", 6) }
        session = made
        let props: [CFString: Any] = [
            kVTCompressionPropertyKey_RealTime: true,
            kVTCompressionPropertyKey_ProfileLevel: kVTProfileLevel_H264_High_AutoLevel,
            kVTCompressionPropertyKey_AllowFrameReordering: false,
            kVTCompressionPropertyKey_AverageBitRate: kbps * 1000,
            kVTCompressionPropertyKey_ExpectedFrameRate: fps,
            kVTCompressionPropertyKey_MaxKeyFrameInterval: fps * 2,
            kVTCompressionPropertyKey_ColorPrimaries: kCVImageBufferColorPrimaries_ITU_R_709_2,
            kVTCompressionPropertyKey_TransferFunction: kCVImageBufferTransferFunction_ITU_R_709_2,
            kVTCompressionPropertyKey_YCbCrMatrix: kCVImageBufferYCbCrMatrix_ITU_R_709_2,
        ]
        for (key, value) in props {
            let set = VTSessionSetProperty(session, key: key, value: value as CFTypeRef)
            if set != noErr { log("encoder ignores \(key) (\(set))") }
        }
        VTCompressionSessionPrepareToEncodeFrames(session)
    }

    func finish() {
        VTCompressionSessionCompleteFrames(session, untilPresentationTimeStamp: .invalid)
        VTCompressionSessionInvalidate(session)
    }

    func encode(_ buffer: CVPixelBuffer, keyframe: Bool) {
        let pts = CMClockGetTime(CMClockGetHostTimeClock())
        let props = keyframe ? [kVTEncodeFrameOptionKey_ForceKeyFrame: kCFBooleanTrue] as CFDictionary : nil
        VTCompressionSessionEncodeFrame(session, imageBuffer: buffer, presentationTimeStamp: pts,
                                        duration: .invalid, frameProperties: props,
                                        infoFlagsOut: nil) { [weak self] status, _, sample in
            guard status == noErr, let sample else {
                if status != noErr { log("encode failed (\(status))") }
                return
            }
            self?.send(sample)
        }
    }

    /// AVCC (length-prefixed) to Annex B (start codes), with SPS/PPS before each keyframe so
    /// a fresh decoder can start there.
    private func send(_ sample: CMSampleBuffer) {
        guard let block = CMSampleBufferGetDataBuffer(sample),
              let format = CMSampleBufferGetFormatDescription(sample) else { return }
        let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false)
            as? [[CFString: Any]]
        let key = !((attachments?.first?[kCMSampleAttachmentKey_NotSync] as? Bool) ?? false)
        let start = Data([0, 0, 0, 1])
        var out = Data()
        var sets = 0, nalHeader: Int32 = 4
        CMVideoFormatDescriptionGetH264ParameterSetAtIndex(
            format, parameterSetIndex: 0, parameterSetPointerOut: nil, parameterSetSizeOut: nil,
            parameterSetCountOut: &sets, nalUnitHeaderLengthOut: &nalHeader)
        if key {
            for i in 0..<sets {
                var ptr: UnsafePointer<UInt8>?
                var size = 0
                if CMVideoFormatDescriptionGetH264ParameterSetAtIndex(
                    format, parameterSetIndex: i, parameterSetPointerOut: &ptr,
                    parameterSetSizeOut: &size, parameterSetCountOut: nil,
                    nalUnitHeaderLengthOut: nil) == noErr, let ptr {
                    out += start
                    out.append(ptr, count: size)
                }
            }
        }
        let length = CMBlockBufferGetDataLength(block)
        var avcc = [UInt8](repeating: 0, count: length)
        guard CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: length,
                                         destination: &avcc) == noErr else { return }
        let prefix = Int(nalHeader)
        var i = 0
        while i + prefix <= length {
            var n = 0
            for b in avcc[i..<(i + prefix)] { n = n << 8 | Int(b) }
            i += prefix
            guard n > 0, i + n <= length else { break }
            out += start
            out.append(contentsOf: avcc[i..<(i + n)])
            i += n
        }
        let pts = UInt64(max(0, CMSampleBufferGetPresentationTimeStamp(sample).seconds * 1_000_000))
        encoded &+= 1
        emit(MSG_VIDEO, Data([key ? 1 : 0]) + le(pts), out)
    }
}

// MARK: - pointer

// (interval, leeway). While still, the looser timer lets macOS batch wakeups and idle.
let POINTER_MOVING_PACE: (DispatchTimeInterval, DispatchTimeInterval) = (.milliseconds(8), .milliseconds(1))
let POINTER_STILL_PACE: (DispatchTimeInterval, DispatchTimeInterval) = (.milliseconds(50), .milliseconds(10))
let POINTER_STILL_AFTER = 1.0   // seconds without a move before polling slowly

/// Where the pointer is on the captured display, and what it looks like, for the device to
/// draw. Polled at 120 Hz while it moves and 20 Hz once it has been still for a second, so a
/// resting pointer doesn't keep the Mac awake; positions go out whenever they change, and the
/// shape is checked every fourth poll. An event tap would need no polling at all, but also
/// Accessibility access. Runs on the main thread (AppKit draws the cursor's image).
final class Pointer {
    private let display: CGDirectDisplayID
    private let size: (w: Int, h: Int)
    private var bounds = CGRect.zero
    private var boundsAt = 0.0
    private var last: (Int32, Int32, UInt8)?
    private var lastShape = Data()
    private var tick = 0
    private var timer: DispatchSourceTimer?
    private var moving = true
    private var movedAt = 0.0
    var moves: UInt32 = 0

    init(display: CGDirectDisplayID, width: Int, height: Int) {
        self.display = display
        size = (width, height)
    }

    func start() {
        let timer = DispatchSource.makeTimerSource(queue: .main)
        timer.setEventHandler { [weak self] in self?.poll() }
        self.timer = timer
        pace(moving: true)
        timer.resume()
    }

    private func pace(moving: Bool) {
        self.moving = moving
        let (every, leeway) = moving ? POINTER_MOVING_PACE : POINTER_STILL_PACE
        timer?.schedule(deadline: .now() + every, repeating: every, leeway: leeway)
    }

    func stop() {
        timer?.cancel()
        timer = nil
    }

    private func poll() {
        let now = nowSeconds()
        if now - boundsAt > 0.5 {   // the person may move the display around
            bounds = CGDisplayBounds(display)
            boundsAt = now
        }
        guard bounds.width > 0, bounds.height > 0, let at = CGEvent(source: nil)?.location else { return }
        let sx = Double(size.w) / bounds.width, sy = Double(size.h) / bounds.height
        let inside = bounds.contains(at)
        tick += 1
        if inside && (tick % 4 == 0 || last?.2 != 1) { shape(sx) }
        var state: (Int32, Int32, UInt8) = (last?.0 ?? 0, last?.1 ?? 0, 0)
        if inside {
            state = (Int32(((at.x - bounds.minX) * sx).rounded()), Int32(((at.y - bounds.minY) * sy).rounded()), 1)
        }
        if let last, last == state {
            if moving && now - movedAt > POINTER_STILL_AFTER { pace(moving: false) }
            return
        }
        last = state
        movedAt = now
        if !moving { pace(moving: true) }
        moves &+= 1
        emit(MSG_CURSOR, le(state.0) + le(state.1) + Data([state.2]))
    }

    private func shape(_ scale: Double) {
        guard let cursor = NSCursor.currentSystem else { return }
        let image = cursor.image
        let w = min(512, max(1, Int((image.size.width * scale).rounded())))
        let h = min(512, max(1, Int((image.size.height * scale).rounded())))
        // Premultiplied RGBA, top row first: what the device's bitmap takes.
        guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4,
                                  space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue),
              let pixels = ctx.data else { return }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(cgContext: ctx, flipped: false)
        image.draw(in: NSRect(x: 0, y: 0, width: w, height: h))
        NSGraphicsContext.restoreGraphicsState()
        let rgba = Data(bytes: pixels, count: w * h * 4)
        let head = le(Int32((cursor.hotSpot.x * scale).rounded())) + le(Int32((cursor.hotSpot.y * scale).rounded()))
            + le(UInt32(w)) + le(UInt32(h))
        if head + rgba == lastShape { return }
        lastShape = head + rgba
        emit(MSG_SPRITE, head, rgba)
    }
}

// MARK: - capture

/// What to stream: a display, the picture size (or the box it is fitted into), how often.
struct Target {
    var display: CGDirectDisplayID
    var width: Int, height: Int, fps: Int, kbps: Int
    var fit: Bool
}

/// One for the whole session. Changing size, rate or display reconfigures it in place: the
/// first encoder in a process takes up to two seconds to start, later ones a millisecond.
final class Capture: NSObject, SCStreamOutput, SCStreamDelegate {
    private let devicePointer = opts["cursor"] != nil
    private let testPattern = opts["source"] == "pattern"
    private let queue = DispatchQueue(label: "extendx.capture", qos: .userInteractive)
    // Used on the queue, where frames arrive:
    private var live: SCStream?   // frames from any other stream belong to an earlier setup
    private var width = 0, height = 0
    private var encoder: Encoder?
    private var last: CVPixelBuffer?
    private var lastAt = 0.0
    private var refines = 3
    private var captured: UInt32 = 0, encodedBefore: UInt32 = 0
    // Used on the main thread:
    private var streams: [SCStream] = []
    private var pointer: Pointer?
    private var timers: [DispatchSourceTimer] = []
    private var generation = 0

    func run() {
        queue.async { Encoder(width: 640, height: 360, fps: 30, kbps: 1000).finish() }   // warm up
        // A still screen sends nothing. Encoding the last picture again a few times after it
        // stops lets the encoder sharpen it (its first take of a big change is rough).
        every(0.05) { [weak self] in
            guard let self, let last = self.last, self.refines < 3, nowSeconds() - self.lastAt >= 0.05 else { return }
            self.refines += 1
            self.encoder?.encode(last, keyframe: false)
        }
        var before: (UInt32, UInt32, UInt32) = (0, 0, 0)
        every(1) { [weak self] in
            guard let self else { return }
            let now = (self.captured, self.encodedBefore &+ (self.encoder?.encoded ?? 0), self.pointer?.moves ?? 0)
            emit(MSG_STATS, le(now.0 &- before.0) + le(now.1 &- before.1) + le(now.2 &- before.2))
            before = now
        }
        var pending = ""
        readStdin { [weak self] data in
            pending += String(decoding: data, as: UTF8.self)
            while let end = pending.firstIndex(of: "\n") {
                let words = pending[..<end].split(separator: " ").compactMap { Int($0) }
                let command = pending[..<end].split(separator: " ").first ?? ""
                pending.removeSubrange(...end)
                if command == "key" {
                    self?.queue.async { self?.keyframe() }
                } else if command == "stream", words.count == 6 {
                    let target = Target(display: CGDirectDisplayID(words[0]), width: words[1], height: words[2],
                                        fps: max(10, words[3]), kbps: max(500, words[4]), fit: words[5] != 0)
                    DispatchQueue.main.async { self?.apply(target) }
                }
            }
        }
        if opts["display"] != nil || opts["width"] != nil {   // else: wait for "stream"
            apply(Target(display: CGDirectDisplayID(number("display", Int(CGMainDisplayID()))),
                         width: number("width", 1920), height: number("height", 1080),
                         fps: max(10, number("fps", 60)), kbps: max(500, number("bitrate", 20000)),
                         fit: opts["fit"] != nil))
        }
    }

    private func every(_ seconds: Double, _ work: @escaping () -> Void) {
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + seconds, repeating: seconds)
        timer.setEventHandler(handler: work)
        timer.resume()
        timers.append(timer)
    }

    private func apply(_ target: Target) {
        generation += 1
        let mine = generation
        if testPattern {
            queue.sync { switchTo(nil, target.width & ~1, target.height & ~1, target, source: nil) }
            pattern(target.fps, mine)
            return
        }
        find(target.display, tries: 40) { screen in
            DispatchQueue.main.async {
                guard mine == self.generation else { return }   // a newer change came meanwhile
                var size = (target.width & ~1, target.height & ~1)
                var source: (Int, Int)?
                if target.fit {
                    // Never enlarged; even sizes keep 4:2:0 encoders happy.
                    let mode = CGDisplayCopyDisplayMode(target.display)
                    let sw = mode?.pixelWidth ?? screen.width, sh = mode?.pixelHeight ?? screen.height
                    let s = min(1.0, Double(target.width) / Double(sw), Double(target.height) / Double(sh))
                    size = (max(2, Int((Double(sw) * s).rounded()) & ~1), max(2, Int((Double(sh) * s).rounded()) & ~1))
                    source = (sw, sh)
                    log("mirroring \(sw)x\(sh), sent as \(size.0)x\(size.1)")
                }
                self.begin(screen, size, target, source)
            }
        }
    }

    /// The display, once ScreenCaptureKit lists it (a new virtual display takes a moment).
    private func find(_ display: CGDirectDisplayID, tries: Int, _ found: @escaping (SCDisplay) -> Void) {
        SCShareableContent.getWithCompletionHandler { content, error in
            if let error = error as NSError?, error.code == SCStreamError.userDeclined.rawValue {
                fail("Screen Recording is off for ExtendX: allow it in System Settings > Privacy & Security", 5)
            }
            if let screen = content?.displays.first(where: { $0.displayID == display }) {
                found(screen)
            } else if tries > 0 {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) { self.find(display, tries: tries - 1, found) }
            } else {
                fail("display \(display) is not available to capture (\(error?.localizedDescription ?? "not listed"))", 4)
            }
        }
    }

    /// A new stream for every change: a new stream always opens with a picture, even of a
    /// still screen, so the device never waits for something to move.
    private func begin(_ screen: SCDisplay, _ size: (Int, Int), _ target: Target, _ source: (Int, Int)?) {
        let config = SCStreamConfiguration()
        config.width = size.0
        config.height = size.1
        config.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(target.fps))
        config.pixelFormat = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
        config.colorMatrix = CGDisplayStream.yCbCrMatrix_ITU_R_709_2
        config.colorSpaceName = CGColorSpace.sRGB
        config.showsCursor = !devicePointer
        config.queueDepth = 5
        let stream = SCStream(filter: SCContentFilter(display: screen, excludingWindows: []),
                              configuration: config, delegate: self)
        do {
            try stream.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)
        } catch {
            fail("could not capture the display: \(error.localizedDescription)", 4)
        }
        // Switch over before the first frame can arrive, so the size goes out ahead of it.
        queue.sync { switchTo(stream, size.0, size.1, target, source: source) }
        stream.startCapture { error in
            if let error = error as NSError? {
                if error.code == SCStreamError.userDeclined.rawValue {
                    fail("Screen Recording is off for ExtendX: allow it in System Settings > Privacy & Security", 5)
                }
                fail("could not start capturing: \(error.localizedDescription)", 4)
            }
        }
        for old in streams { old.stopCapture(completionHandler: nil) }
        streams = [stream]
        pointer?.stop()
        pointer = nil
        if devicePointer {
            pointer = Pointer(display: target.display, width: size.0, height: size.1)
            pointer?.start()
        }
    }

    private func switchTo(_ stream: SCStream?, _ w: Int, _ h: Int, _ target: Target, source: (Int, Int)?) {
        live = stream
        if let old = encoder {
            old.finish()   // everything of the old size is out before the new size is announced
            encodedBefore &+= old.encoded
        }
        last = nil
        refines = 3
        (width, height) = (w, h)
        if let source { emit(MSG_SOURCE, le(UInt32(source.0)) + le(UInt32(source.1))) }
        emit(MSG_FORMAT, le(UInt32(w)) + le(UInt32(h)))
        encoder = Encoder(width: w, height: h, fps: target.fps, kbps: target.kbps)
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, stream === live, sample.isValid,
              let info = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false)
                as? [[SCStreamFrameInfo: Any]],
              let raw = info.first?[.status] as? Int, SCFrameStatus(rawValue: raw) == .complete,
              let buffer = CMSampleBufferGetImageBuffer(sample),
              CVPixelBufferGetWidth(buffer) == width, CVPixelBufferGetHeight(buffer) == height else { return }
        frame(buffer)
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        queue.async {
            if stream === self.live { fail("capture stopped: \(error.localizedDescription)", 4) }
        }
    }

    private func frame(_ buffer: CVPixelBuffer) {
        captured &+= 1
        last = buffer
        lastAt = nowSeconds()
        refines = 0
        encoder?.encode(buffer, keyframe: false)
    }

    /// Asked for after a drop: re-encode what is on screen now, so a still screen answers too.
    private func keyframe() {
        guard let last else { return }
        refines = 0
        encoder?.encode(last, keyframe: true)
    }

    /// For tests: moves for half a second, then holds still for one, like a person working.
    private func pattern(_ fps: Int, _ mine: Int) {
        var pool: CVPixelBufferPool?
        let attrs: [CFString: Any] = [
            kCVPixelBufferPixelFormatTypeKey: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
            kCVPixelBufferWidthKey: width, kCVPixelBufferHeightKey: height,
            kCVPixelBufferIOSurfacePropertiesKey: [:] as CFDictionary,
        ]
        CVPixelBufferPoolCreate(nil, nil, attrs as CFDictionary, &pool)
        var n = 0
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now(), repeating: 1.0 / Double(fps))
        timer.setEventHandler { [weak self] in
            guard let self, let pool else { return }
            if mine != self.generation {
                timer.cancel()
                return
            }
            n += 1
            if n % (fps * 3 / 2) > fps / 2 && n > 1 { return }
            var made: CVPixelBuffer?
            CVPixelBufferPoolCreatePixelBuffer(nil, pool, &made)
            guard let buffer = made else { return }
            CVPixelBufferLockBaseAddress(buffer, [])
            let shift = n * 4   // a local: the captured counter is checked on every access
            for plane in 0..<2 {
                let base = CVPixelBufferGetBaseAddressOfPlane(buffer, plane)!.assumingMemoryBound(to: UInt8.self)
                let stride = CVPixelBufferGetBytesPerRowOfPlane(buffer, plane)
                for y in 0..<CVPixelBufferGetHeightOfPlane(buffer, plane) {
                    let row = base + y * stride
                    for x in 0..<stride { row[x] = plane == 0 ? UInt8(truncatingIfNeeded: (x ^ y) &+ shift) : 128 }
                }
            }
            CVPixelBufferUnlockBaseAddress(buffer, [])
            self.frame(buffer)
        }
        timer.resume()
    }
}

// MARK: - sound

/// A Core Audio tap on everything the Mac plays, muted on the Mac while it is read, turned
/// into the format the device plays.
final class Sound {
    private var tap = AudioObjectID(kAudioObjectUnknown)
    private var device = AudioObjectID(kAudioObjectUnknown)
    private var proc: AudioDeviceIOProcID?
    private let queue = DispatchQueue(label: "extendx.sound", qos: .userInteractive)
    private let out = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 48000, channels: 2, interleaved: true)!

    func start() {
        guard #available(macOS 14.2, *) else { fail("sound needs macOS 14.2 or newer", 7) }
        let description = CATapDescription(stereoGlobalTapButExcludeProcesses: [])
        description.uuid = UUID()
        description.name = "ExtendX"
        description.isPrivate = true
        description.muteBehavior = .mutedWhenTapped
        check(AudioHardwareCreateProcessTap(description, &tap), "create the sound tap")
        let speaker = defaultOutputUID()
        let aggregate: [String: Any] = [
            kAudioAggregateDeviceNameKey: "ExtendX", kAudioAggregateDeviceUIDKey: UUID().uuidString,
            kAudioAggregateDeviceMainSubDeviceKey: speaker, kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: false, kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: speaker]],
            kAudioAggregateDeviceTapListKey: [[kAudioSubTapDriftCompensationKey: true,
                                               kAudioSubTapUIDKey: description.uuid.uuidString]],
        ]
        check(AudioHardwareCreateAggregateDevice(aggregate as CFDictionary, &device), "create the sound device")
        var asbd = AudioStreamBasicDescription()
        var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        var address = AudioObjectPropertyAddress(mSelector: kAudioTapPropertyFormat,
                                                 mScope: kAudioObjectPropertyScopeGlobal,
                                                 mElement: kAudioObjectPropertyElementMain)
        check(AudioObjectGetPropertyData(tap, &address, 0, nil, &size, &asbd), "read the sound format")
        guard let input = AVAudioFormat(streamDescription: &asbd),
              let converter = AVAudioConverter(from: input, to: out) else { fail("unusable sound format", 7) }
        let out = self.out
        check(AudioDeviceCreateIOProcIDWithBlock(&proc, device, queue) { _, data, _, _, _ in
            guard let source = AVAudioPCMBuffer(pcmFormat: input, bufferListNoCopy: data, deallocator: nil),
                  source.frameLength > 0 else { return }
            let room = AVAudioFrameCount(Double(source.frameLength) * 48000 / input.sampleRate) + 64
            guard let converted = AVAudioPCMBuffer(pcmFormat: out, frameCapacity: room) else { return }
            var given = false
            converter.convert(to: converted, error: nil) { _, status in
                if given {
                    status.pointee = .noDataNow
                    return nil
                }
                given = true
                status.pointee = .haveData
                return source
            }
            guard converted.frameLength > 0, let samples = converted.int16ChannelData else { return }
            writeAll(Data(bytes: samples[0], count: Int(converted.frameLength) * 4))
        }, "read the sound")
        check(AudioDeviceStart(device, proc), "start the sound")
        log("sound: \(Int(input.sampleRate)) Hz, muted on this Mac while it plays on the device")
    }

    private func check(_ status: OSStatus, _ what: String) {
        if status != noErr { fail("could not \(what) (\(status))", 7) }
    }

    private func defaultOutputUID() -> String {
        var id = AudioObjectID(kAudioObjectUnknown)
        var size = UInt32(MemoryLayout<AudioObjectID>.size)
        var address = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDefaultOutputDevice,
                                                 mScope: kAudioObjectPropertyScopeGlobal,
                                                 mElement: kAudioObjectPropertyElementMain)
        check(AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size, &id),
              "find the speakers")
        var uid: Unmanaged<CFString>?
        size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        address.mSelector = kAudioDevicePropertyDeviceUID
        check(AudioObjectGetPropertyData(id, &address, 0, nil, &size, &uid), "name the speakers")
        return uid!.takeRetainedValue() as String
    }
}

// MARK: - main

signal(SIGPIPE, SIG_IGN)
switch CommandLine.arguments.dropFirst().first {
case "display":
    runDisplay()
case "capture":
    let capture = Capture()
    DispatchQueue.main.async { capture.run() }
    dispatchMain()
case "audio":
    let sound = Sound()
    sound.start()
    readStdin { _ in }
    dispatchMain()
default:
    fail("usage: extendx-mac display|capture|audio [options] (see the top of extendx-mac.swift)", 2)
}
