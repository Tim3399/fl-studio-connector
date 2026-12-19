// fltap: records only what FL Studio plays, with a Core Audio process tap (macOS 14.4+).
// No virtual audio driver needed. Writes interleaved float32 stereo to stdout until stdin
// closes or the process is terminated. The first stderr line is "rate=<Hz> channels=2".
//
// Usage: fltap [bundle-id-prefix]     default: com.image-line
import AudioToolbox
import CoreAudio
import Foundation

func fail(_ msg: String, _ code: Int32 = 1) -> Never {
    FileHandle.standardError.write(("fltap: " + msg + "\n").data(using: .utf8)!)
    exit(code)
}

func check(_ status: OSStatus, _ what: String) {
    if status != noErr { fail("\(what) fehlgeschlagen (OSStatus \(status))") }
}

func address(_ selector: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal,
                               mElement: kAudioObjectPropertyElementMain)
}

func objectIDs(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector) -> [AudioObjectID] {
    var addr = address(selector)
    var size: UInt32 = 0
    check(AudioObjectGetPropertyDataSize(object, &addr, 0, nil, &size), "Größe lesen")
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    check(AudioObjectGetPropertyData(object, &addr, 0, nil, &size, &ids), "Liste lesen")
    return ids
}

func string(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector) -> String? {
    var addr = address(selector)
    var size = UInt32(MemoryLayout<CFString?>.size)
    var value: Unmanaged<CFString>?
    guard AudioObjectGetPropertyData(object, &addr, 0, nil, &size, &value) == noErr, let v = value else { return nil }
    return v.takeRetainedValue() as String
}

let prefix = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "com.image-line"
let procs = objectIDs(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyProcessObjectList)
    .filter { (string($0, kAudioProcessPropertyBundleID) ?? "").hasPrefix(prefix) }
if procs.isEmpty { fail("Kein Audio-Prozess mit Bundle-ID '\(prefix)*'. Läuft FL Studio?", 2) }

let tapDesc = CATapDescription(stereoMixdownOfProcesses: procs)
tapDesc.uuid = UUID()
tapDesc.muteBehavior = .unmuted
tapDesc.isPrivate = true
tapDesc.name = "FLLink"
var tapID = AudioObjectID(kAudioObjectUnknown)
check(AudioHardwareCreateProcessTap(tapDesc, &tapID), "Process-Tap anlegen")

var outID = AudioObjectID(kAudioObjectUnknown)
var addr = address(kAudioHardwarePropertyDefaultSystemOutputDevice)
var size = UInt32(MemoryLayout<AudioObjectID>.size)
check(AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &outID), "Ausgabegerät lesen")
guard let outUID = string(outID, kAudioDevicePropertyDeviceUID) else { fail("Ausgabegerät ohne UID") }

let aggDesc: [String: Any] = [
    kAudioAggregateDeviceNameKey: "FLLink Tap",
    kAudioAggregateDeviceUIDKey: UUID().uuidString,
    kAudioAggregateDeviceMainSubDeviceKey: outUID,
    kAudioAggregateDeviceIsPrivateKey: true,
    kAudioAggregateDeviceIsStackedKey: false,
    kAudioAggregateDeviceTapAutoStartKey: true,
    kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: outUID]],
    kAudioAggregateDeviceTapListKey: [[kAudioSubTapDriftCompensationKey: true,
                                       kAudioSubTapUIDKey: tapDesc.uuid.uuidString]],
]
var aggID = AudioObjectID(kAudioObjectUnknown)
check(AudioHardwareCreateAggregateDevice(aggDesc as CFDictionary, &aggID), "Aggregat-Gerät anlegen")

func cleanup() {
    AudioHardwareDestroyAggregateDevice(aggID)
    AudioHardwareDestroyProcessTap(tapID)
}

var format = AudioStreamBasicDescription()
addr = address(kAudioTapPropertyFormat)
size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
check(AudioObjectGetPropertyData(tapID, &addr, 0, nil, &size, &format), "Tap-Format lesen")
if format.mFormatID != kAudioFormatLinearPCM || format.mFormatFlags & kAudioFormatFlagIsFloat == 0 || format.mBitsPerChannel != 32 {
    cleanup(); fail("Unerwartetes Tap-Format \(format)")
}
let channels = Int(format.mChannelsPerFrame)
FileHandle.standardError.write("rate=\(Int(format.mSampleRate)) channels=2\n".data(using: .utf8)!)

let out = FileHandle.standardOutput
let queue = DispatchQueue(label: "fltap")
var procID: AudioDeviceIOProcID?
check(AudioDeviceCreateIOProcIDWithBlock(&procID, aggID, queue) { _, input, _, _, _ in
    let list = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: input))
    guard list.count > 0, let first = list[0].mData else { return }
    var stereo: [Float32]
    if list.count >= 2, let second = list[1].mData {              // non-interleaved: one buffer per channel
        let n = Int(list[0].mDataByteSize) / 4
        let l = first.assumingMemoryBound(to: Float32.self), r = second.assumingMemoryBound(to: Float32.self)
        stereo = [Float32](repeating: 0, count: n * 2)
        for i in 0..<n { stereo[2 * i] = l[i]; stereo[2 * i + 1] = r[i] }
    } else {                                                        // interleaved
        let ch = max(Int(list[0].mNumberChannels), 1)
        let n = Int(list[0].mDataByteSize) / 4 / ch
        let p = first.assumingMemoryBound(to: Float32.self)
        stereo = [Float32](repeating: 0, count: n * 2)
        for i in 0..<n { stereo[2 * i] = p[i * ch]; stereo[2 * i + 1] = p[i * ch + min(1, ch - 1)] }
    }
    stereo.withUnsafeBytes { buf in
        do { try out.write(contentsOf: buf) } catch { cleanup(); exit(0) }   // reader went away
    }
}, "IOProc anlegen")
_ = channels

for sig in [SIGINT, SIGTERM, SIGPIPE] {
    signal(sig, SIG_IGN)
    let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    src.setEventHandler { AudioDeviceStop(aggID, procID); cleanup(); exit(0) }
    src.resume()
}
check(AudioDeviceStart(aggID, procID), "Aufnahme starten")

DispatchQueue.global().async {              // stop when the host closes stdin
    _ = FileHandle.standardInput.readDataToEndOfFile()
    AudioDeviceStop(aggID, procID); cleanup(); exit(0)
}
dispatchMain()
