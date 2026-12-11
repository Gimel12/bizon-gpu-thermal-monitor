#!/usr/bin/env python3
"""Read available GPU temperatures and board telemetry on a Linux NVIDIA host.

Use python3 -I gpu_temps.py, or sudo python3 -I gpu_temps.py for privileged sensors. The primary VRAM channel
is available without root on some driver versions. For PCI ID 10de:2bb5,
the reader falls back to the hottest GDDR7 chip when that channel is absent.
No GPU settings are modified. Tested on drivers 580.82.07 and 620.70.10.
Sensor decoding follows LACT's NVIDIA thermal-channel implementation:
https://github.com/ilya-zlobintsev/LACT/blob/master/lact-daemon/src/server/gpu_controller/nvidia/nvapi.rs
"""
import csv
import ctypes as ct
import datetime
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

UInt = ct.c_uint32
Int = ct.c_int32
Byte = ct.c_uint8
Handle = ct.c_void_p


class Channel(ct.Structure):
    _fields_ = [('class_id', UInt), ('kind', UInt), ('location', UInt), ('gpu', UInt),
                ('scale', Int), ('offset', Int), ('minimum', Int), ('maximum', Int),
                ('simulation', Byte), ('flags', Byte), ('hw_offset', Int),
                ('reserved', Byte * 28), ('data', Byte * 16)]


class ChannelInfo(ct.Structure):
    _fields_ = [('version', UInt), ('mask', UInt), ('reserved', Byte * 32),
                ('channels', Channel * 32), ('primary', Byte * 5)]


class ChannelStatus(ct.Structure):
    _fields_ = [('version', UInt), ('mask', UInt), ('reserved', Byte * 32),
                ('temperatures', Int * 32)]


class SensorRead(ct.Structure):
    _fields_ = [('flags', ct.c_uint16), ('status', ct.c_uint16), ('offset', UInt),
                ('write_mask', ct.c_uint64), ('value', ct.c_uint64)]


class HotspotRequest(ct.Structure):
    _fields_ = [('version', UInt), ('count', UInt), ('reads', SensorRead * 256)]


def primary_temperature(info, status, kind):
    index = info.primary[kind]
    if index >= 32 or not info.mask & (1 << index) or info.channels[index].kind != kind:
        return None
    value = status.temperatures[index] / 256
    return value if 0 < value < 255 else None


def gddr7_memory_temperature(reader, handle):
    """Return the hottest valid chip for the 32-chip GB202 Server Edition board."""
    if reader is None:
        return None
    request = HotspotRequest()
    request.version = ct.sizeof(request) | (1 << 16)
    partitions, words = 8, 5
    request.count = partitions * words
    for partition in range(partitions):
        for word in range(words):  # Four data words then their validity mask.
            operation = request.reads[partition * words + word]
            operation.flags = 1 | 4 | 16
            operation.offset = 0x9024c0 + 0x4000 * partition + 4 * word
    if reader(handle, ct.byref(request)) != 0:
        return None
    temperatures = []
    for partition in range(partitions):
        group = request.reads[partition * words:(partition + 1) * words]
        validity = group[-1]
        if validity.status or ((validity.value >> 24) & 0xf) != 0xf:
            return None
        for operation in group[:4]:
            raw = operation.value
            if operation.status or raw >> 16 == 0xbadf:
                return None
            codes = [(raw >> shift) & 0xff for shift in (16, 24)]
            valid_codes = [value for value in codes if 10 <= value <= 80]
            if not valid_codes:
                return None
            temperatures.append(2 * max(valid_codes) - 40)
    return max(temperatures)


def hotspot_temperature(reader, handle):
    if reader is None:
        return None
    request = HotspotRequest()
    request.version = ct.sizeof(request) | (1 << 16)
    request.count = 1
    sensor = request.reads[0]
    sensor.flags = 1 | 4 | 16  # Read one 32-bit global register.
    sensor.offset = 0xad0aa0     # GB202 aggregate die-hotspot sensor.
    if reader(handle, ct.byref(request)) != 0 or sensor.status != 0:
        return None
    if sensor.value >> 16 != 0x4000:
        return None
    value = (sensor.value & 0xffff) / 256
    return value if 0 < value <= 130 else None


def check(code):
    if code:
        raise RuntimeError(f'NVIDIA thermal query returned status {code}')


def display(value):
    return 'N/A' if value is None else f'{value:.1f}'


# The first spelling in each group is used when the driver publishes no query manifest.
SMI_FIELDS = {
    'bus': ('pci.bus_id',), 'device': ('pci.device_id',), 'uuid': ('uuid',), 'serial': ('serial',),
    'core': ('temperature.gpu',), 'vram': ('temperature.memory',), 'hotspot': ('temperature.gpu_max',),
    'margin': ('temperature.gpu.tlimit',), 'watts': ('power.draw.average', 'power.draw'),
    'util': ('utilization.gpu',), 'gpu_clock_mhz': ('clocks.current.graphics', 'clocks.gr'),
    'memory_clock_mhz': ('clocks.current.memory', 'clocks.mem'),
    'sw_thermal': ('clocks_event_reasons.sw_thermal_slowdown', 'clocks_throttle_reasons.sw_thermal_slowdown'),
    'hw_thermal': ('clocks_event_reasons.hw_thermal_slowdown', 'clocks_throttle_reasons.hw_thermal_slowdown'),
    'sw_thermal_us': ('clocks_event_reasons_counters.sw_thermal_slowdown',),
    'hw_thermal_us': ('clocks_event_reasons_counters.hw_thermal_slowdown',),
}
BASIC_FIELDS = {'bus': 'pci.bus_id', 'device': 'pci.device_id', 'uuid': 'uuid', 'serial': 'serial',
                'core': 'temperature.gpu', 'watts': 'power.draw', 'util': 'utilization.gpu'}
PCI_ROOT = Path('/sys/bus/pci')
BDF = re.compile(r'([0-9a-f]{4,8}):([0-9a-f]{2}):([0-9a-f]{2})\.([0-7])', re.I)


def number(text):
    try:
        value = float(text)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def slot_directory():
    slots = {}
    for location in (PCI_ROOT / 'slots').glob('*/address'):
        try:
            address = location.read_text().strip().lower()
        except OSError:
            continue
        slots.setdefault(address, []).append(location.parent.name)
    return slots


def physical_slot(address, slots):
    try:
        label = (PCI_ROOT / 'devices' / address / 'physical_slot').read_text().strip()
    except OSError:
        label = ''
    # The PCI core exports slot addresses without the function number.
    if not label:
        names = slots.get(address.rsplit('.', 1)[0], [])
        label = names[0] if len(names) == 1 else ''
    return f'Slot {label}' if label else f'PCI {address}'


def query_inventory(executable, columns):
    command = [executable, '--query-gpu=' + ','.join(columns.values()), '--format=csv,noheader,nounits']
    result = subprocess.run(command, capture_output=True, text=True, timeout=3)
    slots = slot_directory()
    cards, device_ids = [], {}
    for row in csv.reader(result.stdout.splitlines(), skipinitialspace=True):
        if len(row) != len(columns):
            continue
        fields = {key: item.strip() for key, item in zip(columns, row)}
        match = BDF.fullmatch(fields['bus'])
        if not match:
            continue
        domain, bus, device, function = match.groups()
        address = f'{int(domain, 16):04x}:{bus.lower()}:{device.lower()}.{function}'
        card = {key: number(fields.get(key)) for key in
                ('core', 'margin', 'vram', 'hotspot', 'watts', 'util', 'gpu_clock_mhz', 'memory_clock_mhz')}
        states = {'active': True, 'not active': False}
        for key in ('sw_thermal', 'hw_thermal'):
            card[key] = states.get(fields.get(key, '').lower())
        for key in ('sw_thermal_us', 'hw_thermal_us'):
            counter = fields.get(key, '')
            card[key] = int(counter) if counter.isdecimal() else None
        card.update(bus=address, slot=physical_slot(address, slots),
                    serial=fields.get('serial', 'N/A'), uuid=fields.get('uuid', 'N/A'))
        cards.append(card)
        device_ids[address] = fields.get('device', '').lower()
    # Multi-function cards may share a physical slot. Keep their UI labels unambiguous.
    labels = [card['slot'] for card in cards]
    for card in cards:
        if labels.count(card['slot']) > 1:
            card['slot'] = f"{card['slot']} ({card['bus']})"
    return result, cards, device_ids


def diagnostic(result):
    lines = [line.strip() for output in (result.stderr, result.stdout)
             for line in output.splitlines() if line.strip() and not BDF.match(line.strip())]
    detail = ' '.join(lines)[:360]
    return f'nvidia-smi exited with status {result.returncode}. {detail}'.strip()


def inventory():
    executable = shutil.which('nvidia-smi')
    if not executable:
        raise RuntimeError('nvidia-smi was not found on PATH. Install the NVIDIA Linux driver and its utilities.')
    # Driver releases add and rename columns. Ask the installed binary which names it understands.
    help_result = subprocess.run([executable, '--help-query-gpu'], capture_output=True, text=True, timeout=2)
    available = {field for line in help_result.stdout.splitlines() if line.startswith('"')
                 for field in re.findall(r'"([^"]+)"', line)}
    columns = {}
    for key, candidates in SMI_FIELDS.items():
        supported = next((field for field in candidates if field in available), None)
        if supported is not None:
            columns[key] = supported
    if 'bus' not in columns:
        columns = BASIC_FIELDS
    result, cards, ids = query_inventory(executable, columns)
    # Some older manifests advertise fields unavailable to their actual query parser.
    message = diagnostic(result)
    parser_error = any(term in message.lower() for term in ('not a valid field', 'invalid field', 'unknown field'))
    if not cards and parser_error and columns != BASIC_FIELDS:
        result, cards, ids = query_inventory(executable, BASIC_FIELDS)
        message = diagnostic(result)
    if not cards:
        if result.returncode or result.stdout.strip() or result.stderr.strip():
            raise RuntimeError(message)
        raise RuntimeError('nvidia-smi returned no GPUs.')
    return cards, ids, message if result.returncode else None


def add_driver_temperatures(cards, device_ids):
    driver = ct.CDLL('libnvidia-api.so.1')
    query = driver.nvapi_QueryInterface
    query.argtypes = [UInt]
    query.restype = Handle

    def method(identifier, *args, optional=False):
        ptr = query(identifier)
        if not ptr:
            if optional:
                return None
            raise RuntimeError(f'Installed NVIDIA driver lacks sensor method {identifier:#x}')
        return ct.CFUNCTYPE(Int, *args)(ptr)

    check(method(0x0150e828)())
    handles = (Handle * 64)()
    count = UInt()
    check(method(0xe5ac921f, ct.POINTER(Handle), ct.POINTER(UInt))(handles, ct.byref(count)))
    get_bus = method(0x1be0b8e5, Handle, ct.POINTER(UInt))
    get_info = method(0x0bc8163d, Handle, ct.POINTER(ChannelInfo), optional=True)
    get_status = method(0x65fe3aad, Handle, ct.POINTER(ChannelStatus), optional=True)
    read_sensor = method(0x2eb3c140, Handle, ct.POINTER(HotspotRequest), optional=True) if os.geteuid() == 0 else None

    # This NVAPI query reports only an 8-bit bus number. Enrich a card only when BOTH
    # inventories have exactly one candidate, including on multi-domain systems.
    handles_by_bus = {}
    for handle in handles[:count.value]:
        bus = UInt()
        if get_bus(handle, ct.byref(bus)) == 0:
            handles_by_bus.setdefault(bus.value, []).append(handle)
        else:
            # Its bus could coincide with another handle. The identity is uncertain.
            return
    by_bus = {}
    for card in cards:
        bus = int(card['bus'].split(':')[-2], 16)
        by_bus.setdefault(bus, []).append(card)
    for bus, candidates in by_bus.items():
        targets = handles_by_bus.get(bus, [])
        if len(candidates) != 1 or len(targets) != 1:
            continue
        card, handle = candidates[0], targets[0]
        info = ChannelInfo()
        info.version = ct.sizeof(info) | (2 << 16)
        info.primary[:] = [255] * 5
        status = ChannelStatus()
        status.version = ct.sizeof(status) | (2 << 16)
        if get_info and get_status and not get_info(handle, ct.byref(info)):
            status.mask = info.mask
            if not get_status(handle, ct.byref(status)):
                for key, kind in [('core', 0), ('vram', 3)]:
                    value = primary_temperature(info, status, kind)
                    if value is not None:
                        card[key] = round(value, 1)
        if device_ids.get(card['bus']) == '0x2bb510de':
            if card['vram'] is None:
                card['vram'] = gddr7_memory_temperature(read_sensor, handle)
            if card['hotspot'] is None:
                value = hotspot_temperature(read_sensor, handle)
                if value is not None:
                    card['hotspot'] = round(value, 1)


def sample():
    data = {'ts': datetime.datetime.now().timestamp(), 'gpus': []}
    try:
        cards, device_ids, warning = inventory()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        data['error'] = str(exc)
        return data
    data['gpus'] = sorted(cards, key=lambda card: card['bus'])
    if warning:
        data['error'] = warning
    try:
        add_driver_temperatures(cards, device_ids)
    except (OSError, RuntimeError, AttributeError):
        # NVAPI is optional. Keep all native nvidia-smi readings.
        pass
    return data


def main():
    reading = sample()
    print(datetime.datetime.fromtimestamp(reading['ts']).astimezone().isoformat(timespec='seconds'))
    print('PCI address     Serial          Busy %   Board W    GPU C   VRAM C   Hotspot C')
    for card in reading['gpus']:
        print(f"{card['bus']:14}  {card['serial']:13}   {display(card['util']):>5}   "
              f"{display(card['watts']):>7}   {display(card['core']):>6}   "
              f"{display(card['vram']):>6}   {display(card['hotspot']):>9}")
    if reading.get('error'):
        print(reading['error'], file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
