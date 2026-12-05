"""Lossless patches against full tool results visible to the same model call."""
from difflib import SequenceMatcher
from functools import lru_cache
import json
import re

from minhash import Index, signature

MIN_CHARS = 256
MIN_SAVING = 64


@lru_cache(maxsize=64)
def content_signature(text):
    # Number changes are common in snapshots. Mask only for retrieval.
    return signature(re.sub(r"\d+", " NUM ", text))


def edits(before, after):
    old, new = before.splitlines(keepends=True), after.splitlines(keepends=True)
    matcher = SequenceMatcher(None, old, new, autojunk=False)
    return [[i, j, "".join(new[k:l])] for op, i, j, k, l in matcher.get_opcodes()
            if op != "equal"]


def apply_edits(before, patch):
    lines = before.splitlines(keepends=True)
    for start, stop, replacement in reversed(patch):
        lines[start:stop] = [replacement]
    return "".join(lines)


def character_patch(before, after, base):
    """Encode a localized change inside a long line using Unicode character offsets."""
    limit = min(len(before), len(after))
    start = 0
    while start < limit and before[start] == after[start]:
        start += 1
    end = 0
    while end < limit - start and before[-1-end] == after[-1-end]:
        end += 1
    stop = len(before) - end
    replacement = after[start:len(after)-end]
    if before[:start] + replacement + before[stop:] != after:
        return after
    return (f"[reuse source {base + 1}; replace zero-based Unicode character range "
            f"[{start},{stop}) with JSON string]\n" + json.dumps(replacement, ensure_ascii=False))


def render(messages, *, threshold=0.50):
    """Build a provider-facing view. Only full results in this exact view can be bases."""
    view = list(messages)
    index = Index()
    labelled = set()
    folded = 0
    for pos, message in enumerate(messages):
        name = message.get("name")
        if message["role"] != "tool" or name not in ("read_file", "grep", "bash", "list_files"):
            continue
        raw = message["text"]
        if len(raw) < MIN_CHARS or raw.startswith(("ERROR:", "BLOCKED:")):
            continue
        sig = content_signature(raw)
        for score, base in index.ranked(sig)[:3]:
            if score < threshold:
                break
            original = messages[base]["text"]
            patch = edits(original, raw)
            label = f"[source {base + 1}]\n"
            packed = (f"[reuse source {base + 1}; replace zero-based half-open line ranges "
                      "[start,end) with exact JSON strings]\n" +
                      json.dumps(patch, ensure_ascii=False, separators=(",", ":")))
            if len(packed) >= len(raw) // 2 and original != raw:
                alternative = character_patch(original, raw, base)
                if len(alternative) < len(packed):
                    packed = alternative
            overhead = 0 if base in labelled else len(label)
            if len(packed) + overhead + MIN_SAVING >= len(raw):
                continue
            if apply_edits(original, patch) != raw:
                continue
            view[base] = dict(messages[base], text=label + original)
            view[pos] = dict(message, text=packed)
            labelled.add(base)
            folded += 1
            break
        if view[pos] is message:
            index.add(pos, sig)
    return view, folded
