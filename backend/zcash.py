from hashlib import blake2b
import io


ALPHABET = 'qpzry9x8gf2tvdw0s3jn54khce6mua7l'
GENERATORS = (0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3)
BECH32M = 0x2bc830a3


def polymod(prefix, values):
    expanded = [ord(c) >> 5 for c in prefix] + [0] + [ord(c) & 31 for c in prefix]
    check = 1
    for value in expanded + list(values):
        high = check >> 25
        check = ((check & 0x1ffffff) << 5) ^ value
        for i, generator in enumerate(GENERATORS):
            if high & (1 << i):
                check ^= generator
    return check


def sapling_address(receiver):
    bits = int.from_bytes(receiver, 'big') << 1
    values = [(bits >> shift) & 31 for shift in range(340, -1, -5)]
    check = polymod('zs', values + [0] * 6) ^ 1
    return 'zs1' + ''.join(ALPHABET[v] for v in values + [(check >> shift) & 31 for shift in range(25, -1, -5)])


def unjumble(data):
    # ZIP 316 uses a four-round Feistel construction with personalized BLAKE2b.
    left_len = min(64, len(data) // 2)
    left, right = data[:left_len], data[left_len:]
    for round_number in (1, 0):
        person = b'UA_F4Jumble_H' + bytes((round_number, 0, 0))
        left = bytes(a ^ b for a, b in zip(left, blake2b(right, digest_size=left_len, person=person).digest()))
        blocks = (
            blake2b(left, person=b'UA_F4Jumble_G' + bytes((round_number,)) + i.to_bytes(2, 'little')).digest()
            for i in range((len(right) + 63) // 64)
        )
        right = bytes(a ^ b for a, b in zip(right, b''.join(blocks)))
    return left + right


def compact_size(stream):
    first = stream.read(1)
    if not first:
        raise ValueError('Invalid Unified Address receiver encoding.')
    value = first[0]
    if value < 253:
        return value
    length = {253: 2, 254: 4, 255: 8}[value]
    data = stream.read(length)
    number = int.from_bytes(data, 'little')
    if len(data) != length or number < {2: 253, 4: 65536, 8: 4294967296}[length] or number > 0x2000000:
        raise ValueError('Invalid Unified Address receiver encoding.')
    return number


def shielded_receiver(address):
    """Return the exact Sapling receiver this integration will pay on mainnet."""
    prefix, _, encoded = address.rpartition('1')
    if prefix not in {'u', 'zs'} or not 6 < len(encoded) <= 510 or any(c not in ALPHABET for c in encoded):
        raise ValueError('Enter a mainnet Zcash Unified Address with a Sapling receiver or a Sapling address.')
    values = [ALPHABET.index(c) for c in encoded]
    if polymod(prefix, values) != (BECH32M if prefix == 'u' else 1):
        raise ValueError('Zcash address checksum is invalid.')
    payload = values[:-6]
    number = 0
    for value in payload:
        number = (number << 5) | value
    padding = 5 * len(payload) % 8
    if padding >= 5 or number & ((1 << padding) - 1):
        raise ValueError('Invalid Zcash address encoding.')
    raw = (number >> padding).to_bytes(5 * len(payload) // 8, 'big')
    if prefix == 'zs':
        if len(raw) != 43:
            raise ValueError('Invalid Sapling receiver length.')
        return address
    if len(raw) < 48:
        raise ValueError('Invalid Unified Address length.')
    decoded = unjumble(raw)
    if decoded[-16:] != b'u' + bytes(15):
        raise ValueError('Invalid Unified Address padding.')
    stream = io.BytesIO(decoded[:-16])
    previous, receiver = -1, None
    while stream.tell() < len(decoded) - 16:
        code, length = compact_size(stream), compact_size(stream)
        value = stream.read(length)
        if code <= previous or len(value) != length or not length:
            raise ValueError('Invalid Unified Address receiver encoding.')
        if code == 2:
            if length != 43:
                raise ValueError('Invalid Sapling receiver length.')
            receiver = value
        previous = code
    if receiver is None:
        raise ValueError('This payout route requires a Sapling receiver. Use a Unified Address that includes one.')
    return sapling_address(receiver)
