"""Map linear sums to local carry chains joined by a parallel prefix network."""

from . import Netlist, Rail
from .arithmetic import UnsupportedArithmetic, _Words, terms


def _operands(region):
    """Group launch terms by weight, allowing a third addend at the low bit."""
    words = []
    for _, width, coefficients in terms(region):
        columns = [[] for _ in range(width)]
        for bits, weight in sorted(coefficients.items()):
            if len(bits) != 1:
                raise UnsupportedArithmetic("prefix requires linear terms")
            for i in range(width):
                if (weight >> i) & 1:
                    columns[i].append(Rail(bits[0]))
        if any(not c or len(c) > (3 if i == 0 else 2) for i, c in enumerate(columns[:-1])):
            raise UnsupportedArithmetic("prefix requires two operands plus optional carry-in")
        if len(columns[-1]) > 2 or len(columns) < 2:
            raise UnsupportedArithmetic("unsupported prefix width or final column")
        words.append(columns)
    return words


def mapper(region, *, increment=False):
    """Join pairs of adjacent full adders with a Brent–Kung carry tree."""
    gates = {}

    def cell(op, *args):
        wire = len(region.launch) + len(gates)
        gates[wire] = op, args
        return Rail(wire)

    try:
        operands = _operands(region)
    except UnsupportedArithmetic:
        outputs = _bitwise_add(region, cell, increment=increment)
    else:
        outputs = [a for columns in operands
                   for a in add_columns(cell, columns, increment=increment)]
    return Netlist(gates, outputs)


def add_columns(cell, columns, *, increment=False):
    """Return the low bits of a two-row sum. Only the carry output may have no terms."""
    if (not columns or any(not c for c in columns[:-1])
            or any(len(c) > (3 if i == 0 else 2) for i, c in enumerate(columns))
            or not columns[0]):
        raise UnsupportedArithmetic("prefix needs two rows and an optional carry-in")

    def carry(a, b, cin):
        if a is None or b is None or cin is None:
            args = [x for x in (a, b, cin) if x is not None]
            return cell("sand", *args) if len(args) == 2 else None
        return cell("smaj", a, b, cin)

    def parity(*bits):
        args = [x for x in bits if x is not None]
        if len(args) == 1:
            return args[0]
        return cell("sxor" if len(args) == 2 else "sxor3", *args)

    # F(0) <= F(1), so F(cin) = majority(F(0), F(1), cin).
    # The first block has a known cin. Other blocks compute both
    # endpoints, representing a constant zero by None inside the mapper.
    extra = not columns[-1]
    data = columns[:-1] if extra else columns
    cin = columns[0][2] if len(columns[0]) == 3 else None
    pairs = [(c[0], c[1] if len(c) > 1 else None) for c in data]
    chunks = [pairs[i:i+2] for i in range(0, len(pairs), 2)]
    states = []
    local = []
    for index, group in enumerate(chunks):
        if index == len(chunks)-1:
            break
        low = cin if index == 0 else None
        high = None
        local.append([])
        for pos, (a, b) in enumerate(group):
            if increment:
                local[-1].append(parity(a, b, low))
            low = carry(a, b, low)
            if index:
                if pos == 0:
                    high = ~cell("sand", ~a, ~b) if b else a
                else:
                    high = carry(a, b, high)
        states.append((low, high))

    def merge(j, i):
        a, b = states[j]
        low, high = states[i]
        states[j] = carry(a, b, low), carry(a, b, high) if high is not None else None

    # Combine neighboring groups on the way up the tree, then fill
    # in the prefixes that were skipped at each doubling of the span.
    n = len(states)
    stride = 1
    while stride < n:
        for j in range(2*stride-1, n, 2*stride):
            merge(j, j-stride)
        stride *= 2
    while stride > 1:
        stride //= 2
        for j in range(3*stride-1, n, 2*stride):
            merge(j, j-stride)

    result = []
    for i, group in enumerate(chunks):
        c = cin if i == 0 else states[i-1][0]
        # The zero-carry endpoint already computes the internal carries
        # of this block's sum. Delay that one sum instead of both operands,
        # then add the prefix carry with a chain of half adders.
        if increment and i < len(local):
            if i == 0:
                result.extend(local[i])
                continue
            for j, bit in enumerate(local[i]):
                result.append(parity(bit, c))
                if j+1 < len(group):
                    c = carry(bit, None, c)
            continue
        for j, (a, b) in enumerate(group):
            result.append(parity(parity(a, b), c) if increment else parity(a, b, c))
            if j+1 < len(group) or (extra and i+1 == len(chunks)):
                c = carry(a, b, c)
    if extra:
        if c is None:
            raise UnsupportedArithmetic("constant final carry")
        result.append(c)
    return result


def _bitwise_add(region, cell, *, increment):
    """Keep bitwise operations on operands, then use a prefix for the final sum."""
    binary = ("$and", "$or", "$xor", "$xnor")
    words = _Words(region, extra=(*binary, "$not", "$sub"))
    kinds = {op[0] for op in words.ops.values()}
    if "$mul" in kinds or not kinds.intersection(("$add", "$sub")):
        raise UnsupportedArithmetic("prefix requires a sum or difference")
    if kinds == {"$add"} and not increment:
        raise UnsupportedArithmetic("operand requires a bit-level proof")

    values = {q: Rail(index) for q, index in words.inputs.items()}
    values.update({"0": False, "1": True})
    pending = {}

    def bit(x):
        if x not in values:
            name = words.driver[x]
            result = add_columns(cell, pending.pop(name), increment=increment)
            values.update(zip(words.ops[name][3], result, strict=True))
        return values[x]

    def mask(kind, a, b):
        if type(a) is bool:
            a, b = b, a
        if type(b) is bool:
            if kind == "$and":
                return a if b else False
            if kind == "$or":
                return True if b else a
            if b == (kind == "$xnor"):
                return a
            return not a if type(a) is bool else ~a
        if kind == "$and":
            return cell("sand", a, b)
        if kind == "$or":
            return ~cell("sand", ~a, ~b)
        pair = cell("sxor", a, b)
        return ~pair if kind == "$xnor" else pair

    def row(port, invert=False):
        # Flatten only full low slices. Truncation before any other use
        # has to be preserved by materializing the producer's output.
        source = words.driver.get(port[0])
        if source in pending and not invert and words.ops[source][3][:len(port)] == port:
            return pending[source][:len(port)]
        out = []
        for x in port:
            ref = bit(x)
            if type(ref) is bool:
                if ref != invert:
                    raise UnsupportedArithmetic("prefix would require a tied one")
                out.append([])
            else:
                out.append([~ref if invert else ref])
        return out

    for name in words.order():
        kind, a, b, y = words.ops[name]
        width = len(y)

        def extend(port):
            fill = port[-1] if name in words.signed else "0"
            return (port + [fill]*width)[:width]

        a, b = extend(a), extend(b)
        if kind in binary:
            for x, z, out in zip(a, b, y):
                values[out] = mask(kind, bit(x), bit(z))
        else:
            # A - B = ~(~A + B) modulo 2**width, requiring only rail swaps.
            left, right = row(a, kind == "$sub"), row(b)
            columns = [x + z for x, z in zip(left, right)]
            if kind == "$sub":
                result = add_columns(cell, columns, increment=increment)
                values.update(zip(y, (~x for x in result), strict=True))
            else:
                pending[name] = columns
    result = [bit(x) for x in words.roots]
    if any(type(x) is bool for x in result):
        raise UnsupportedArithmetic("constant receiver lacks a pulsed source")
    return result
