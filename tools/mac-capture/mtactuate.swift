// mtactuate.swift: fire Magic Trackpad haptics on demand through macOS's private
// MultitouchSupport MTActuator API, with millisecond timestamps, so each actuation can be
// matched to the Bluetooth packet PacketLogger records at the same moment.
// Read-only toward the system except for asking the trackpad to buzz (the same thing
// HapticKey and other apps do). Nothing is installed.
//
//   swift mtactuate.swift list                       # show multitouch devices and their IDs
//   swift mtactuate.swift plist                      # save Apple's built-in actuation table -> actuations.plist
//   swift mtactuate.swift fire 6 6 6                 # fire actuation 6 three times (external trackpad)
//   swift mtactuate.swift sweep                      # IDs 1-6,15,16, 3x each, 2 s apart (the capture run)
//   options: --device 0xID  --gap 2.0  --u1 0 --u2 0 --u3 2.0
import Foundation
import IOKit
import MachO

let fwPath = "/System/Library/PrivateFrameworks/MultitouchSupport.framework/MultitouchSupport"
guard let lib = dlopen(fwPath, RTLD_NOW) else { print("dlopen failed: \(String(cString: dlerror()))"); exit(1) }
func sym<T>(_ name: String, _ t: T.Type) -> T {
    guard let p = dlsym(lib, name) else { print("missing symbol \(name)"); exit(1) }
    return unsafeBitCast(p, to: t)
}
typealias CreateFn = @convention(c) (UInt64) -> Unmanaged<CFTypeRef>?
typealias OpenFn = @convention(c) (CFTypeRef) -> Int32
typealias ActFn = @convention(c) (CFTypeRef, Int32, UInt32, Float, Float) -> Int32
let MTActuatorCreateFromDeviceID = sym("MTActuatorCreateFromDeviceID", CreateFn.self)
let MTActuatorOpen = sym("MTActuatorOpen", OpenFn.self)
let MTActuatorClose = sym("MTActuatorClose", OpenFn.self)
let MTActuatorActuate = sym("MTActuatorActuate", ActFn.self)

let fmt = DateFormatter(); fmt.dateFormat = "HH:mm:ss.SSS"
func stamp() -> String { fmt.string(from: Date()) }

struct Dev { let id: UInt64; let product: String; let builtIn: Bool; let actuation: Bool; let props: NSDictionary }
func devices() -> [Dev] {
    var it: io_iterator_t = 0
    guard IOServiceGetMatchingServices(kIOMainPortDefault, IOServiceMatching("AppleMultitouchDevice"), &it) == KERN_SUCCESS else { return [] }
    var out: [Dev] = []
    while true {
        let s = IOIteratorNext(it); if s == 0 { break }
        var props: Unmanaged<CFMutableDictionary>?
        if IORegistryEntryCreateCFProperties(s, &props, kCFAllocatorDefault, 0) == KERN_SUCCESS, let d = props?.takeRetainedValue() as NSDictionary? {
            out.append(Dev(id: (d["Multitouch ID"] as? NSNumber)?.uint64Value ?? 0,
                           product: (d["Product"] as? String) ?? "?",
                           builtIn: (d["MT Built-In"] as? NSNumber)?.boolValue ?? false,
                           actuation: (d["ActuationSupported"] as? NSNumber)?.boolValue ?? false,
                           props: d))
        }
        IOObjectRelease(s)
    }
    IOObjectRelease(it)
    return out
}

var args = Array(CommandLine.arguments.dropFirst())
func opt(_ k: String, _ def: String) -> String {
    if let i = args.firstIndex(of: k), i + 1 < args.count { let v = args[i + 1]; args.removeSubrange(i...i + 1); return v }
    return def
}
let devArg = opt("--device", ""), gap = Double(opt("--gap", "2.0"))!
let u1 = UInt32(opt("--u1", "0"))!, u2 = Float(opt("--u2", "0"))!, u3 = Float(opt("--u3", "2.0"))!
let cmd = args.first ?? "help"

func pickDevice() -> UInt64 {
    if !devArg.isEmpty { return UInt64(devArg.replacingOccurrences(of: "0x", with: ""), radix: 16)! }
    let ext = devices().filter { $0.actuation && !$0.builtIn }
    guard let d = ext.first else { print("No external actuation-capable trackpad found. Run 'list' and pass --device 0xID."); exit(1) }
    print("using \(d.product) id=0x\(String(d.id, radix: 16))")
    return d.id
}

func fire(_ ids: [Int32]) {
    let dev = pickDevice()
    guard let ref = MTActuatorCreateFromDeviceID(dev)?.takeRetainedValue() else { print("MTActuatorCreateFromDeviceID failed"); exit(1) }
    let o = MTActuatorOpen(ref); print("\(stamp()) open -> 0x\(String(UInt32(bitPattern: o), radix: 16))")
    if o != 0 { exit(1) }
    print("\(stamp()) START (5 s lead-in, keep fingers off the trackpad)"); Thread.sleep(forTimeInterval: 5)
    for id in ids {
        let r = MTActuatorActuate(ref, id, u1, u2, u3)
        print("\(stamp()) ACTUATE id=\(id) u1=\(u1) u2=\(u2) u3=\(u3) -> 0x\(String(UInt32(bitPattern: r), radix: 16))")
        fflush(stdout)
        Thread.sleep(forTimeInterval: gap)
    }
    _ = MTActuatorClose(ref); print("\(stamp()) END")
}

switch cmd {
case "list":
    for d in devices() {
        print("id=0x\(String(d.id, radix: 16)) product=\(d.product) builtIn=\(d.builtIn) ActuationSupported=\(d.actuation)")
        for k in ["Family ID", "Transport", "Force Supported", "ForceSupported", "Sensor Columns", "Sensor Rows", "Firmware Version", "ActuationSupported"] {
            if let v = d.props[k] { print("    \(k) = \(v)") }
        }
    }
case "plist":
    var found = false
    for i in 0..<_dyld_image_count() {
        let name = String(cString: _dyld_get_image_name(i))
        guard name.contains("MultitouchSupport.framework"), let hdr = _dyld_get_image_header(i) else { continue }
        var size: UInt = 0
        let h64 = UnsafeRawPointer(hdr).assumingMemoryBound(to: mach_header_64.self)
        if let p = getsectiondata(h64, "__TEXT", "__tpad_act_plist", &size) {
            let data = Data(bytes: p, count: Int(size))
            try! data.write(to: URL(fileURLWithPath: "actuations.plist"))
            print("wrote actuations.plist (\(size) bytes). Run: plutil -convert xml1 actuations.plist"); found = true
        }
    }
    if !found { print("section __tpad_act_plist not found (newer macOS may have moved it); not fatal, skip this step") }
case "fire":
    fire(args.dropFirst().compactMap { Int32($0) })
case "sweep":
    var ids: [Int32] = []
    for id: Int32 in [1, 2, 3, 4, 5, 6, 15, 16] { ids += [id, id, id] }
    fire(ids)
default:
    print("usage: swift mtactuate.swift list | plist | fire ID... | sweep  [--device 0xID --gap 2 --u1 0 --u2 0 --u3 2.0]")
}
