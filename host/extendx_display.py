"""Find, resize and locate Windows displays, including the virtual ones used to extend.

Windows has no API that creates a monitor, so extending needs an indirect display
driver (IddCx) installed by the user. Such a driver presents itself as a display adapter
with no graphics hardware behind it. Once it has added a monitor, Windows treats it like
any other display, so ExtendX only has to find it, set it to the device's resolution and
capture its corner of the desktop.

Every coordinate here is in physical pixels. The caller must already be per-monitor
DPI aware, or Windows reports a scaled desktop and the capture rectangle is wrong.
"""
import ctypes
import ctypes.wintypes as wintypes
from collections import namedtuple
from ctypes import POINTER, byref, c_int, c_long, c_uint, c_ulong, c_void_p

user32 = ctypes.windll.user32

# DISPLAY_DEVICE.StateFlags
ATTACHED, MULTI_DRIVER, PRIMARY, MIRRORING = 0x01, 0x02, 0x04, 0x08

# DEVMODE.dmFields
DM_POSITION, DM_BITSPERPEL = 0x00000020, 0x00040000
DM_PELSWIDTH, DM_PELSHEIGHT, DM_DISPLAYFREQUENCY = 0x00080000, 0x00100000, 0x00400000

# ChangeDisplaySettingsEx flags and results
CDS_UPDATEREGISTRY, CDS_TEST, CDS_NORESET, CDS_RESET = 0x01, 0x02, 0x10000000, 0x40000000
DISP_CHANGE_SUCCESSFUL, DISP_CHANGE_RESTART = 0, 1

ENUM_CURRENT_SETTINGS = -1

# Display adapters driven by real graphics hardware. Anything else is a driver
# pretending to be a monitor, which is what extending needs. Indirect display drivers
# enumerate in several ways and share no common prefix: a root device (ROOT\), or a
# child of the driver's own virtual bus, which reports a bare VID_ hardware ID. So
# recognise the hardware instead, and treat the rest as virtual.
REAL_ADAPTERS = ("PCI\\", "ACPI\\")

# Drivers built for this job. They are offered ahead of any other software adapter,
# because one can also belong to a USB dock or to another screen-sharing app that is
# already streaming it. Keys are uppercase and matched as prefixes.
DEDICATED_DRIVERS = ("ROOT\\MTTVDD", "ROOT\\VIRTUALDISPLAYDRIVER",
                     "ROOT\\IDDSAMPLEDRIVER", "ROOT\\USBMMIDD")

# Names for messages only. Detection never depends on this list.
KNOWN_DRIVERS = {
    "ROOT\\MTTVDD": "Virtual Display Driver",
    "ROOT\\VIRTUALDISPLAYDRIVER": "Virtual Display Driver (Rust)",
    "ROOT\\IDDSAMPLEDRIVER": "IddSampleDriver",
    "ROOT\\USBMMIDD": "usbmmidd",
    "VID_DATRONICSOFT_PID_SPACEDESK": "spacedesk",
    "ROOT\\METAVIRTUALSCREENDRIVER": "Meta Virtual Monitor",
}


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32),
        ("DeviceString", wintypes.WCHAR * 128), ("StateFlags", wintypes.DWORD),
        ("DeviceID", wintypes.WCHAR * 128), ("DeviceKey", wintypes.WCHAR * 128),
    ]


class DEVMODEW(ctypes.Structure):
    """The printer fields are unused but hold the layout Windows expects."""

    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
        ("dmPositionX", c_long), ("dmPositionY", c_long),
        ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
        ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
        ("dmDisplayFlags", wintypes.DWORD), ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD), ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD), ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD), ("dmPanningHeight", wintypes.DWORD),
    ]


class Display(namedtuple("Display", "name adapter device_id flags x y width height refresh")):
    """One Windows display: `name` is the \\\\.\\DISPLAYn device the Win32 calls take."""

    @property
    def attached(self):
        return bool(self.flags & ATTACHED)

    @property
    def primary(self):
        return bool(self.flags & PRIMARY)

    @property
    def virtual(self):
        """True when no real graphics hardware drives this display."""
        return not self.device_id.upper().startswith(REAL_ADAPTERS)

    @property
    def dedicated(self):
        """True for a driver whose only purpose is adding a display."""
        return self.device_id.upper().startswith(DEDICATED_DRIVERS)

    @property
    def driver(self):
        device = self.device_id.upper()
        for prefix, label in KNOWN_DRIVERS.items():
            if device.startswith(prefix):
                return label
        return self.adapter

    @property
    def rect(self):
        return self.x, self.y, self.width, self.height

    @property
    def size(self):
        return self.width, self.height

    def label(self):
        where = "primary" if self.primary else f"at {self.x},{self.y}"
        return f"{self.name[4:]} {self.width}x{self.height} ({where}, {self.driver})"


def _current_mode(name):
    mode = DEVMODEW()
    mode.dmSize = ctypes.sizeof(mode)
    if not user32.EnumDisplaySettingsW(name, ENUM_CURRENT_SETTINGS, byref(mode)):
        return None
    return mode


def displays(attached_only=True):
    """Every display Windows knows, in adapter order. Detached ones have no size."""
    found, index = [], 0
    while True:
        device = DISPLAY_DEVICEW()
        device.cb = ctypes.sizeof(device)
        if not user32.EnumDisplayDevicesW(None, index, byref(device), 0):
            return found
        index += 1
        # A mirroring driver clones another display rather than adding one.
        if device.StateFlags & MIRRORING:
            continue
        if attached_only and not device.StateFlags & ATTACHED:
            continue
        mode = _current_mode(device.DeviceName)
        found.append(Display(
            device.DeviceName, device.DeviceString, device.DeviceID, device.StateFlags,
            mode.dmPositionX if mode else 0, mode.dmPositionY if mode else 0,
            mode.dmPelsWidth if mode else 0, mode.dmPelsHeight if mode else 0,
            mode.dmDisplayFrequency if mode else 0))


def primary():
    for display in displays():
        if display.primary:
            return display
    return None


def find(selector):
    """Resolve a --display value: "primary", "extend", DISPLAY2, 2, or a name fragment."""
    choices = displays()
    wanted = (selector or "primary").strip()
    if wanted.lower() == "primary":
        return primary()
    if wanted.lower() == "extend":
        return next(iter(extendable()), None)
    for display in choices:
        short = display.name[4:]          # \\.\DISPLAY2 -> DISPLAY2
        if wanted.lower() in (display.name.lower(), short.lower(), short[7:]):
            return display
    for display in choices:
        if wanted.lower() in display.adapter.lower():
            return display
    return None


def extendable():
    """Attached virtual displays, which is what extending draws on.

    The primary display is never offered: taking it over would mirror, not extend.
    A driver made for the job comes first; `--display` overrides the choice.
    """
    spare = [d for d in displays() if d.virtual and not d.primary and d.width >= 2]
    return sorted(spare, key=lambda d: not d.dedicated)


def modes(name):
    """Sorted (width, height, refresh) the display's driver accepts."""
    found, index = set(), 0
    while True:
        mode = DEVMODEW()
        mode.dmSize = ctypes.sizeof(mode)
        if not user32.EnumDisplaySettingsW(name, index, byref(mode)):
            return sorted(found)
        index += 1
        if mode.dmBitsPerPel >= 24 and mode.dmPelsWidth >= 2 and mode.dmPelsHeight >= 2:
            found.add((int(mode.dmPelsWidth), int(mode.dmPelsHeight), int(mode.dmDisplayFrequency)))


def best_mode(name, width, height, refresh=60):
    """The listed mode closest to the device's panel, preferring one that fits inside it.

    A virtual display driver offers a fixed list, so an exact match is luck. Pixels the
    device has to scale away cost sharpness, so an undersized mode with the right shape
    beats a larger one with the wrong shape.
    """
    available = modes(name)
    if not available:
        return None
    want = width / height

    def cost(mode):
        w, h, hz = mode
        # Aspect first: letterboxing is more visible than a slightly soft picture.
        shape = abs((w / h) - want)
        # Then how much of the panel it fills, counting oversize as twice as bad
        # because the device must shrink it and lose detail.
        fill = (width * height) / (w * h)
        waste = (1 - fill) if fill <= 1 else 2 * (fill - 1)
        return round(shape, 3), round(abs(waste), 2), -min(hz, refresh), -(w * h)

    return min(available, key=cost)


def set_mode(display, width, height, refresh=60, position=None):
    """Resize a display, keeping it where it is unless `position` says otherwise.

    Returns the display's new state, or None if Windows refused the mode.
    """
    mode = DEVMODEW()
    mode.dmSize = ctypes.sizeof(mode)
    mode.dmPelsWidth, mode.dmPelsHeight = width, height
    mode.dmBitsPerPel = 32
    mode.dmFields = DM_PELSWIDTH | DM_PELSHEIGHT | DM_BITSPERPEL
    if refresh:
        mode.dmDisplayFrequency = refresh
        mode.dmFields |= DM_DISPLAYFREQUENCY
    if position is not None:
        mode.dmPositionX, mode.dmPositionY = position
        mode.dmFields |= DM_POSITION
    # Apply in two steps: stage the change for this display, then let Windows lay the
    # desktop out again. Resetting per display leaves a gap or an overlap behind.
    result = user32.ChangeDisplaySettingsExW(display.name, byref(mode), None,
                                             CDS_UPDATEREGISTRY | CDS_NORESET, None)
    if result not in (DISP_CHANGE_SUCCESSFUL, DISP_CHANGE_RESTART):
        return None
    user32.ChangeDisplaySettingsExW(None, None, None, 0, None)
    return find(display.name)


def detach(display):
    """Take a display off the desktop. The driver keeps it, so it can come back."""
    mode = DEVMODEW()
    mode.dmSize = ctypes.sizeof(mode)
    mode.dmFields = DM_POSITION | DM_PELSWIDTH | DM_PELSHEIGHT
    result = user32.ChangeDisplaySettingsExW(display.name, byref(mode), None,
                                            CDS_UPDATEREGISTRY | CDS_NORESET, None)
    user32.ChangeDisplaySettingsExW(None, None, None, 0, None)
    return result in (DISP_CHANGE_SUCCESSFUL, DISP_CHANGE_RESTART)


# --- Desktop Duplication needs the display's place in DXGI's own enumeration -------

class _GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16),
                ("d3", ctypes.c_uint16), ("d4", ctypes.c_ubyte * 8)]


class _RECT(ctypes.Structure):
    _fields_ = [("left", c_int), ("top", c_int), ("right", c_int), ("bottom", c_int)]


class _OUTPUT_DESC(ctypes.Structure):
    _fields_ = [("DeviceName", wintypes.WCHAR * 32), ("DesktopCoordinates", _RECT),
                ("AttachedToDesktop", c_int), ("Rotation", c_uint), ("Monitor", c_void_p)]


def _method(obj, slot, *argtypes, restype=c_long):
    """Call through a COM vtable. ctypes has no IDXGIFactory, and comtypes is a dependency."""
    vtable = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(vtable[slot])


def _release(obj):
    _method(obj, 2, restype=c_ulong)(obj)


def dxgi_outputs():
    """Map each display name to its (adapter index, output index) for ddagrab.

    FFmpeg's ddagrab takes an output index within one adapter, so a virtual display,
    which is an adapter of its own, needs both numbers. Returns {} if DXGI is
    unavailable, which leaves the caller on GDI capture.
    """
    IID_IDXGIFactory1 = "{770aae78-f26f-4dba-a829-253c83d1b387}"
    ENUM_ADAPTERS1, ENUM_OUTPUTS, GET_DESC = 12, 7, 7
    factory = c_void_p()
    iid = _GUID()
    try:
        ctypes.windll.ole32.IIDFromString(ctypes.c_wchar_p(IID_IDXGIFactory1), byref(iid))
        if ctypes.windll.dxgi.CreateDXGIFactory1(byref(iid), byref(factory)) != 0:
            return {}
    except OSError:
        return {}
    found = {}
    try:
        enum_adapters = _method(factory, ENUM_ADAPTERS1, c_uint, POINTER(c_void_p))
        for adapter_index in range(64):
            adapter = c_void_p()
            if enum_adapters(factory, adapter_index, byref(adapter)) != 0:
                break
            try:
                enum_outputs = _method(adapter, ENUM_OUTPUTS, c_uint, POINTER(c_void_p))
                for output_index in range(64):
                    output = c_void_p()
                    if enum_outputs(adapter, output_index, byref(output)) != 0:
                        break
                    try:
                        desc = _OUTPUT_DESC()
                        if _method(output, GET_DESC, POINTER(_OUTPUT_DESC))(output, byref(desc)) == 0:
                            found[desc.DeviceName] = (adapter_index, output_index)
                    finally:
                        _release(output)
            finally:
                _release(adapter)
    finally:
        _release(factory)
    return found


# --- Turning the virtual display on and off -------------------------------------
#
# A virtual display driver adds a monitor, but Windows decides what to show on it,
# and it often makes it a copy of the main screen, or leaves it off. The older
# ChangeDisplaySettingsEx cannot fix either for an indirect (IddCx) display, so
# this uses SetDisplayConfig, the API behind Win+P, on that one monitor's path.
# Every other screen keeps the layout it has.

class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", ctypes.c_uint32), ("HighPart", ctypes.c_int32)]


class _PATH_SOURCE(ctypes.Structure):
    _fields_ = [("adapterId", _LUID), ("id", ctypes.c_uint32),
                ("modeInfoIdx", ctypes.c_uint32), ("statusFlags", ctypes.c_uint32)]


class _RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", ctypes.c_uint32), ("Denominator", ctypes.c_uint32)]


class _PATH_TARGET(ctypes.Structure):
    _fields_ = [("adapterId", _LUID), ("id", ctypes.c_uint32), ("modeInfoIdx", ctypes.c_uint32),
                ("outputTechnology", ctypes.c_uint32), ("rotation", ctypes.c_uint32),
                ("scaling", ctypes.c_uint32), ("refreshRate", _RATIONAL),
                ("scanLineOrdering", ctypes.c_uint32), ("targetAvailable", c_int),
                ("statusFlags", ctypes.c_uint32)]


class _PATH(ctypes.Structure):
    _fields_ = [("sourceInfo", _PATH_SOURCE), ("targetInfo", _PATH_TARGET),
                ("flags", ctypes.c_uint32)]


class _MODE(ctypes.Structure):
    _fields_ = [("infoType", ctypes.c_uint32), ("id", ctypes.c_uint32), ("adapterId", _LUID),
                ("info", ctypes.c_uint64 * 6)]          # the 48-byte union, as raw space


class _TARGET_NAME(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("size", ctypes.c_uint32), ("adapterId", _LUID),
                ("id", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("outputTechnology", ctypes.c_uint32), ("edidManufactureId", ctypes.c_uint16),
                ("edidProductCodeId", ctypes.c_uint16), ("connectorInstance", ctypes.c_uint32),
                ("monitorFriendlyDeviceName", wintypes.WCHAR * 64),
                ("monitorDevicePath", wintypes.WCHAR * 128)]


QDC_ALL_PATHS, QDC_ONLY_ACTIVE_PATHS = 0x1, 0x2
PATH_ACTIVE, MODE_IDX_INVALID = 0x1, 0xFFFFFFFF
SDC_TOPOLOGY_EXTEND, SDC_USE_SUPPLIED, SDC_APPLY = 0x4, 0x20, 0x80
SDC_SAVE, SDC_ALLOW_CHANGES = 0x200, 0x400
CHANGE = SDC_APPLY | SDC_USE_SUPPLIED | SDC_ALLOW_CHANGES | SDC_SAVE


def _query(flags):
    paths, count = c_uint(), c_uint()
    for _ in range(3):         # the layout can change between the two calls
        if user32.GetDisplayConfigBufferSizes(flags, byref(paths), byref(count)):
            return None
        path_info, mode_info = (_PATH * paths.value)(), (_MODE * count.value)()
        result = user32.QueryDisplayConfig(flags, byref(paths), path_info, byref(count),
                                           mode_info, None)
        if result == 0:
            return list(path_info[:paths.value]), list(mode_info[:count.value])
        if result != 122:      # ERROR_INSUFFICIENT_BUFFER: ask again
            return None
    return None


def _monitor_driver(target):
    """The hardware IDs of the driver a monitor comes from, upper case."""
    name = _TARGET_NAME(type=2, size=ctypes.sizeof(_TARGET_NAME),
                        adapterId=target.adapterId, id=target.id)
    if user32.DisplayConfigGetDeviceInfo(byref(name)):
        return []
    # \\?\DISPLAY#MTT1337#1&15ecd195&0&UID256#{guid} is DISPLAY\MTT1337\1&15ecd195&0&UID256
    parts = name.monitorDevicePath[4:].split("#")
    if len(parts) < 3:
        return []
    cfgmgr = ctypes.windll.cfgmgr32
    node, parent = c_uint(), c_uint()
    if cfgmgr.CM_Locate_DevNodeW(byref(node), "\\".join(parts[:3]), 0) or \
            cfgmgr.CM_Get_Parent(byref(parent), node, 0):
        return []
    buffer = ctypes.create_unicode_buffer(1024)
    size, kind = c_ulong(ctypes.sizeof(buffer)), c_ulong()
    if cfgmgr.CM_Get_DevNode_Registry_PropertyW(parent, 2, byref(kind), buffer,  # HARDWAREID
                                                byref(size), 0):
        return []
    return [item.upper() for item in buffer[:size.value // 2].split("\0") if item]


def _ours(target):
    return any(i.startswith(DEDICATED_DRIVERS) for i in _monitor_driver(target))


def _key(info):
    return info.adapterId.LowPart, info.adapterId.HighPart, info.id


def _apply(paths, modes_):
    chosen = (_PATH * len(paths))(*paths)
    mode_info = (_MODE * len(modes_))(*modes_)
    return user32.SetDisplayConfig(len(chosen), chosen, len(modes_), mode_info, CHANGE) == 0


def _plan_on():
    """The active paths with our monitor given a screen of its own, or None."""
    found, every = _query(QDC_ONLY_ACTIVE_PATHS), _query(QDC_ALL_PATHS)
    if not found or not every:
        return None
    paths, modes_ = found
    used = {_key(p.sourceInfo) for p in paths}
    shown = {_key(p.targetInfo) for p in paths}
    sharing = [_key(p.sourceInfo) for p in paths]

    def free_source(adapter):
        ids = sorted({p.sourceInfo.id for p in every[0]
                      if _key(p.sourceInfo)[:2] == adapter and _key(p.sourceInfo) not in used})
        return ids[0] if ids else None

    for path in paths:                  # a copy of another screen: give it its own source
        if sharing.count(_key(path.sourceInfo)) > 1 and _ours(path.targetInfo):
            source = free_source(_key(path.sourceInfo)[:2])
            if source is None:
                return None
            path.sourceInfo.id = source
            path.sourceInfo.modeInfoIdx = path.targetInfo.modeInfoIdx = MODE_IDX_INVALID
            return paths, modes_
    for path in every[0]:               # off: switch on a path from a free source to it
        if path.flags & PATH_ACTIVE or not path.targetInfo.targetAvailable:
            continue
        if _key(path.targetInfo) in shown or _key(path.sourceInfo) in used:
            continue
        if _ours(path.targetInfo):
            path.flags |= PATH_ACTIVE
            path.sourceInfo.modeInfoIdx = path.targetInfo.modeInfoIdx = MODE_IDX_INVALID
            return paths + [path], modes_
    return None


def standby():
    """True if a driver made for extending has a monitor that could be turned on."""
    return not extendable_dedicated() and _plan_on() is not None


def extendable_dedicated():
    return [d for d in extendable() if d.dedicated]


def turn_on():
    """Give the virtual monitor a screen of its own, beside the others.

    Returns the display, or None if there is no monitor to turn on or Windows refused.
    """
    current = extendable_dedicated()
    if current:
        return current[0]
    plan = _plan_on()
    if plan is None or not _apply(*plan):
        return None
    return next(iter(extendable_dedicated()), None)


def turn_off(display):
    """Take the virtual monitor off the desktop again. The driver keeps it."""
    found = _query(QDC_ONLY_ACTIVE_PATHS)
    if found:
        paths, modes_ = found
        keep = [p for p in paths if not _ours(p.targetInfo)]
        if len(keep) < len(paths) and keep and _apply(keep, modes_):
            return True
    return detach(display)
