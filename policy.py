"""Look up verified answers using public task fields and dataset instructions."""
import json
import re

from minhash import Index, signature

DEFAULT_THRESHOLD = 0.50
DOC_ID = re.compile(r"\b(?:(?:CHG|INC|POL)-\d{3,4}|REL-\d+\.\d+)\b", re.I)
DOC_STATUS = (r"approv|authoris", r"reject|declin", r"request|pending",
              r"resolv|closed", r"ongoing|under investigation", r"effective|in force",
              r"draft|for comment")


def compact_id(value):
    return re.sub(r"[^a-z0-9]", "", str(value).casefold())


def whitespace(text):
    return " ".join(text.casefold().split())


def citation_fields(record):
    citation = record["citation"]
    # Deliberately strict on author names and venue aliases: unresolved variants fall through.
    return tuple(json.dumps(citation.get(k), ensure_ascii=False).casefold()
                 for k in ("title", "authors", "venue", "year", "doi"))


def ticket_evidence(body):
    paragraphs = [whitespace(p) for p in re.split(r"\n\s*\n", body) if p.strip()]
    # Drop boilerplate only when all three distinct roles are identifiable.
    groups = (
        [p for p in paragraphs if re.search(r"\be[ -]?\d{4}\b", p)],
        [p for p in paragraphs if p.startswith(("what i tried", "before writing in", "i've already tried"))],
        [p for p in paragraphs if p.startswith(("thanks,", "regards,")) or p.endswith("appreciate any pointers.")],
    )
    if len(paragraphs) == 4 and all(len(group) == 1 for group in groups):
        boilerplate = {group[0] for group in groups}
        remaining = [p for p in paragraphs if p not in boilerplate]
        if len(remaining) == 1 and len(remaining[0].split()) >= 8:
            return "cue", remaining[0]
    return "body", tuple(sorted(paragraphs))


def identity(dataset, record):
    if "scenario" in record:
        if not all(k in record for k in ("scenario", "kind", "target")):
            return None
        return compact_id(record["scenario"]), record["kind"].casefold(), record["target"]
    if dataset == "citations":
        return citation_fields(record)
    if dataset == "docs":
        ids = set(DOC_ID.findall(record["title"].upper()))
        if len(ids) != 1:
            return None
        doc_id = ids.pop()
        if doc_id.startswith("REL-"):
            return (doc_id,)
        statuses = [i for i, pattern in enumerate(DOC_STATUS)
                    if re.search(pattern, whitespace(record["body"]))]
        if len(statuses) == 1:
            return doc_id, statuses[0]
        return None
    # These two datasets encode the decisive cue in free text. Preserve all
    # body words and punctuation, allowing case, wrapping and paragraph order.
    body = tuple(sorted(whitespace(p) for p in re.split(r"\n\s*\n", record["body"]) if p.strip()))
    if dataset == "tickets":
        return tuple(compact_id(record[k]) for k in ("product", "error_code", "platform")), ticket_evidence(record["body"])
    if dataset == "bugs":
        return tuple(whitespace(record[k]) for k in ("exception", "top_frame", "version")), body
    raise ValueError(f"Unsupported schema: {dataset}")


def search_text(record):
    if "citation" in record:
        return " ".join(citation_fields(record))
    return " ".join(str(record.get(k, "")) for k in
                    ("subject", "title", "body", "stacktrace"))


def history_answer(dataset, row):
    if "answer" in row:
        return row["answer"]
    if dataset == "docs":
        return {"category": row["category"], "duplicate_of": row["hid"]}
    if dataset == "citations":
        return row["verdict"]
    fields = ("resolution_id",) if dataset == "tickets" else ("component", "root_cause")
    return {k: row[k] for k in fields}


class TaskPolicy:
    def __init__(self, dataset, threshold=DEFAULT_THRESHOLD):
        self.dataset = dataset
        self.threshold = threshold
        self.index = Index()
        self.records = {}

    def add_verified(self, row, answer):
        key = row.get("hid") or row["tid"]
        self.records[key] = identity(self.dataset, row), answer
        self.index.add(key, signature(search_text(row)))

    def lookup(self, row):
        guard = identity(self.dataset, row)
        if guard is None:
            return None
        matches = []
        for score, key in self.index.ranked(signature(search_text(row))):
            if score < self.threshold:
                break
            previous, answer = self.records[key]
            if guard == previous:
                matches.append((key, score, answer))
        if matches and all(m[2] == matches[0][2] for m in matches):
            return matches[0]
        return None
