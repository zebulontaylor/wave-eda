"""Pack each single-use parity cone into full levels of two- and three-input XORs."""


def reduce(terms, emit):
    """Use ceil(n/3) cells per level without passing a lone input through a relay."""
    if not terms:
        raise ValueError("empty parity tree")
    while len(terms) > 1:
        width = (len(terms)+2)//3
        # Replacing a triple by a pair removes one input. For n >= 2
        # there are enough groups to use pairs for both missing inputs.
        pairs = 3*width - len(terms)
        next_level = []
        start = 0
        for i in range(width):
            size = 2 if i < pairs else 3
            next_level.append(emit("sxor" if size == 2 else "sxor3", terms[start:start+size]))
            start += size
        terms = next_level
    return terms[0]
