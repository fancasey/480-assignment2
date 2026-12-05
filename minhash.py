"""Deterministic MinHash signatures and banded locality-sensitive hashing."""
from collections import defaultdict
from functools import lru_cache
from hashlib import blake2s
import random
import re

SIZE = 128
ROWS = 4
PRIME = 2**31 - 1
_rng = random.Random(480)
PERMUTATIONS = tuple((_rng.randrange(1, PRIME), _rng.randrange(PRIME))
                     for _ in range(SIZE))


@lru_cache(maxsize=8192)
def _column(shingle):
    value = int.from_bytes(blake2s(shingle.encode(), digest_size=8).digest(), "big") % PRIME
    return tuple((a * value + b) % PRIME for a, b in PERMUTATIONS)


def signature(text):
    words = re.findall(r"\w+", text.casefold())
    shingles = {" ".join(words[i:i + 3]) for i in range(len(words) - 2)}
    if not shingles:
        return None
    columns = map(_column, sorted(shingles))
    return tuple(map(min, zip(*columns)))


def similarity(left, right):
    return sum(a == b for a, b in zip(left, right)) / SIZE


class Index:
    def __init__(self):
        self.buckets = defaultdict(list)
        self.signatures = {}

    @staticmethod
    def bands(sig):
        for start in range(0, SIZE, ROWS):
            yield start, sig[start:start + ROWS]

    def add(self, key, sig):
        if sig is None:
            return
        self.signatures[key] = sig
        for band in self.bands(sig):
            self.buckets[band].append(key)

    def ranked(self, sig):
        if sig is None:
            return []
        keys = {key for band in self.bands(sig) for key in self.buckets.get(band, ())}
        return sorted(((similarity(sig, self.signatures[k]), k) for k in keys),
                      key=lambda pair: (-pair[0], pair[1]))
