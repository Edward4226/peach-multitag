"""Local, model-independent evidence review. Python 3.10+ standard library."""

import argparse
from dataclasses import asdict, dataclass, fields, replace
import json
import os
from pathlib import Path
import sys
import tempfile

EXAMPLES = Path(__file__).resolve().parent / "examples"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique_object(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def decode(text):
    return json.loads(text, object_pairs_hook=unique_object)


def string(value):
    require(isinstance(value, str) and value and value == value.strip()
            and value.isprintable(), "expected nonempty trimmed text")
    return value


def version(value):
    require(type(value) is int and value == 1, "expected integer version 1")


class Vocabulary:
    def __init__(self, entries):
        require(isinstance(entries, list) and entries, "empty or invalid vocabulary")
        self.entries = entries
        self.names = {}
        self.tags = {}
        for entry in entries:
            require(isinstance(entry, dict)
                    and {"tag_id", "label", "facet"} <= entry.keys()
                    <= {"tag_id", "label", "facet", "aliases", "parent", "exclusive"},
                    "invalid term fields")
            tag = string(entry["tag_id"])
            require(tag not in self.tags, "duplicate tag_id")
            self.tags[tag] = entry
            for key in entry.keys() - {"aliases"}:
                string(entry[key])
            aliases = entry.get("aliases", [])
            require(isinstance(aliases, list), "aliases must be a list")
            for name in [tag, entry["label"], *aliases]:
                key = string(name).casefold()
                require(self.names.setdefault(key, tag) == tag, "ambiguous alias")
        for tag, entry in self.tags.items():
            if "parent" in entry:
                parent = self.tags.get(entry["parent"])
                require(parent and parent["facet"] == entry["facet"]
                        and "parent" not in parent and "exclusive" not in parent,
                        "expected a same-facet, nonexclusive, top-level parent")

    def lookup(self, name):
        key = string(name).casefold()
        require(key in self.names, "unknown tag or alias")
        return self.names[key]


@dataclass(frozen=True)
class Evidence:
    schema_version: int
    asset_id: str
    tag_id: str
    label: str
    facet: str
    start_ms: int | None
    end_ms: int | None
    source: str
    status: str
    batch_id: str

    @classmethod
    def parse(cls, row, vocab):
        require(isinstance(row, dict) and row.keys() == {f.name for f in fields(cls)},
                "expected the ten v1 evidence fields")
        item = cls(**row)
        version(item.schema_version)
        string(item.asset_id)
        string(item.batch_id)
        tag = vocab.lookup(item.tag_id)
        term = vocab.tags[tag]
        require(vocab.lookup(item.label) == tag and item.facet == term["facet"],
                "label or facet does not match tag")
        a, b = item.start_ms, item.end_ms
        require((a is None and b is None)
                or (type(a) is int and type(b) is int and 0 <= a < b),
                "invalid half-open interval")
        require(item.source in ("manual", "ai", "rule")
                and item.status in ("accepted", "suggested", "rejected"),
                "invalid source or status")
        return replace(item, tag_id=tag, label=term["label"])


def load_batch(rows, vocab):
    seen = set()
    for number, row in enumerate(rows, 1):
        try:
            seen.add(Evidence.parse(row, vocab))
        except ValueError as exc:
            raise ValueError(f"record {number}: {exc}") from exc
    require(seen, "empty batch")
    require(len({r.batch_id for r in seen}) == 1, "one batch_id per import")
    require(len({r.source == "manual" for r in seen}) == 1,
            "manual edits need a separate batch")
    return frozenset(seen)


def read_lines(path):
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            try:
                yield decode(line)
            except ValueError as exc:
                raise ValueError(f"line {number}: {exc}") from exc


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def records(batch):
    return sorted((asdict(row) for row in batch), key=encode)


class Archive:
    def __init__(self, vocab):
        self.vocab = vocab
        self.batches = {}
        self.withdrawn = set()

    def add(self, rows):
        batch = load_batch(rows, self.vocab)
        name = next(iter(batch)).batch_id
        if name in self.batches:
            require(self.batches[name] == batch, "batch_id already has different data")
            return False
        self.batches[name] = batch
        return True

    def undo(self, name):
        require(name in self.batches, "unknown batch_id")
        if name in self.withdrawn:
            return False
        self.withdrawn.add(name)
        return True

    def active(self):
        for name, batch in self.batches.items():
            if name not in self.withdrawn:
                yield from batch

    def dump(self):
        return encode({"archive_version": 1, "vocabulary": self.vocab.entries,
                       "batches": {k: records(v) for k, v in self.batches.items()},
                       "withdrawn": sorted(self.withdrawn)}) + "\n"

    @classmethod
    def read(cls, path):
        data = decode(path.read_text(encoding="utf-8"))
        require(isinstance(data, dict) and data.keys()
                == {"archive_version", "vocabulary", "batches", "withdrawn"},
                "invalid archive")
        version(data["archive_version"])
        result = cls(Vocabulary(data["vocabulary"]))
        require(isinstance(data["batches"], dict)
                and isinstance(data["withdrawn"], list), "invalid batch index")
        for name, rows in data["batches"].items():
            require(isinstance(rows, list) and result.add(rows)
                    and name in result.batches, "invalid batch key")
        for name in data["withdrawn"]:
            require(result.undo(string(name)), "duplicate withdrawal")
        return result


def save(path, text, *, overwrite=False):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", delete=False, dir=path.parent,
                                         prefix="multitag-", suffix=".tmp") as stream:
            temporary = Path(stream.name)
            stream.write(text.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(temporary, path)
        else:
            # Publish a complete snapshot without replacing a pre-existing name.
            os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def change(args):
    path = args.state
    require(not path.is_symlink(), "use a regular local archive path")
    lock = path.with_name(path.name + ".lock")
    lock.mkdir()
    try:
        if path.exists():
            require(args.vocab is None, "vocabulary is fixed at first import")
            archive = Archive.read(path)
        else:
            require(args.command == "ingest", "missing archive")
            terms = args.vocab or EXAMPLES / "tags.json"
            archive = Archive(Vocabulary(decode(terms.read_text(encoding="utf-8"))))
        if args.command == "ingest":
            changed = archive.add(read_lines(args.input))
        else:
            changed = archive.undo(args.batch)
        if changed:
            save(path, archive.dump(), overwrite=True)
        return {"changed": changed, "withdrawn": sorted(archive.withdrawn)}
    finally:
        lock.rmdir()


def resolve(rows, vocab, blocked):
    """Resolve one time slice. Never mutate imported evidence."""
    rejected = {r.tag_id for r in rows if r.status == "rejected"} | blocked
    suggested = {r.tag_id for r in rows if r.status == "suggested"}
    manual = {r.tag_id for r in rows if r.status == "accepted" and r.source == "manual"}
    automatic = {r.tag_id for r in rows if r.status == "accepted" and r.source != "manual"}
    winners = (manual | automatic) - rejected
    groups = {}
    for tag in winners:
        term = vocab.tags[tag]
        if "exclusive" in term:
            groups.setdefault((term["facet"], term["exclusive"]), set()).add(tag)
    conflicts = set()
    for group in groups.values():
        if len(group) > 1:
            preferred = group & manual
            losers = group - preferred if len(preferred) == 1 else group
            conflicts.update(losers)
            winners.difference_update(losers)

    parents = {vocab.tags[t]["parent"] for t in winners if "parent" in vocab.tags[t]}
    accepted = winners | (parents - rejected)
    sources = {tag: set() for tag in winners}
    for row in rows:
        if row.status == "accepted" and row.tag_id in winners:
            sources[row.tag_id].add(row.source)
    return {"direct_sources": {tag: sorted(values) for tag, values in sources.items()},
            "accepted": sorted(accepted), "manual": sorted(winners & manual),
            "automatic": sorted(winners & automatic), "derived": sorted(accepted - winners),
            "suggested": sorted(suggested - accepted - rejected - conflicts),
            "rejected": sorted(rejected), "conflicts": sorted(conflicts)}


def merge(spans, start, end):
    if spans and spans[-1][1] == start:
        spans[-1][1] = end
    else:
        spans.append([start, end])


def timeline(rows, vocab):
    whole = set()
    starts, stops = {}, {}
    for row in rows:
        if row.start_ms is None:
            whole.add(row)
        else:
            starts.setdefault(row.start_ms, set()).add(row)
            stops.setdefault(row.end_ms, set()).add(row)
    veto = {r.tag_id for r in whole if r.status == "rejected"}
    # A localized rejection also disqualifies an unlocated claim for that tag.
    negative = {r.tag_id for r in rows if r.status == "rejected"}
    global_view = resolve(whole, vocab, negative)
    global_view["rejected"] = sorted(veto)
    active = set()
    points = sorted(starts.keys() | stops.keys())
    segments = []
    coverage = {}
    for a, b in zip(points, points[1:]):
        active.difference_update(stops.get(a, ()))
        active.update(starts.get(a, ()))
        if not active:
            continue
        view = resolve(active, vocab, veto)
        for tag in view["accepted"]:
            merge(coverage.setdefault(tag, []), a, b)
        if segments and segments[-1]["end_ms"] == a and segments[-1]["tags"] == view:
            segments[-1]["end_ms"] = b
        else:
            segments.append({"start_ms": a, "end_ms": b, "tags": view})
    return {"accepted": sorted(set(global_view["accepted"]) | coverage.keys()),
            "whole": global_view, "coverage_ms": coverage, "segments": segments}


def review(archive):
    grouped = {}
    for row in archive.active():
        grouped.setdefault(row.asset_id, []).append(row)
    return {asset: timeline(rows, archive.vocab) for asset, rows in grouped.items()}


def effective(archive):
    """Project resolved leaf tags only. Keep source changes and gaps observable."""
    parents = {term["parent"] for term in archive.vocab.tags.values() if "parent" in term}
    direct = {}
    for asset, info in review(archive).items():
        slices = [(None, None, info["whole"])]
        slices.extend((s["start_ms"], s["end_ms"], s["tags"]) for s in info["segments"])
        for start, end, tags in slices:
            for tag, sources in tags["direct_sources"].items():
                if tag in parents:
                    continue
                term = archive.vocab.tags[tag]
                entry = direct.setdefault((asset, tag), {
                    "asset_id": asset, "tag_id": tag, "label": term["label"],
                    "facet": term["facet"], "whole_sources": [], "segments": []})
                if start is None:
                    entry["whole_sources"] = sources
                    continue
                spans = entry["segments"]
                if spans and spans[-1]["end_ms"] == start and spans[-1]["sources"] == sources:
                    spans[-1]["end_ms"] = end
                else:
                    spans.append({"start_ms": start, "end_ms": end, "sources": sources})
    return {"effective_version": 1, "direct": [direct[k] for k in sorted(direct)]}


def find(archive, mode, names):
    wanted = {archive.vocab.lookup(name) for name in names}
    require(wanted and mode in ("asset", "overlap"), "invalid query")
    results = {}
    for asset, info in review(archive).items():
        if not wanted.issubset(info["accepted"]):
            continue
        if mode == "asset":
            results[asset] = None
            continue
        spans = []
        for segment in info["segments"]:
            if wanted.issubset(segment["tags"]["accepted"]):
                merge(spans, segment["start_ms"], segment["end_ms"])
        if spans:
            results[asset] = spans
    return results


def demo():
    vocab = Vocabulary(decode((EXAMPLES / "tags.json").read_text(encoding="utf-8")))
    archive = Archive(vocab)
    archive.add(read_lines(EXAMPLES / "ride.jsonl"))
    cases = [
        ("asset", ["street", "park"], {"ride-01": None}),
        ("overlap", ["street", "park"], {}),
        ("overlap", ["bike", "street", "glasses"], {"ride-01": [[12000, 26000]]}),
        ("overlap", ["bike", "park", "glasses"], {"ride-01": [[30000, 42000]]}),
        ("asset", ["sunny"], {}),
    ]
    for mode, tags, expected in cases:
        actual = find(archive, mode, tags)
        require(actual == expected, "demo query mismatch")
        print(mode, " + ".join(tags), "=>", encode(actual))
    archive.add(read_lines(EXAMPLES / "correction.jsonl"))
    require(not find(archive, "asset", ["glasses"]), "correction failed")
    archive.add(read_lines(EXAMPLES / "manual.jsonl"))
    archive.add(read_lines(EXAMPLES / "replay.jsonl"))
    require(not find(archive, "asset", ["glasses"]), "replay revived rejection")
    archive.undo("ride-sample")
    archive.add(read_lines(EXAMPLES / "ride.jsonl"))
    expected = decode((EXAMPLES / "expected-effective.json").read_text(encoding="utf-8"))
    actual = effective(archive)
    require(actual == expected, "effective snapshot mismatch")
    print("after rejection, replay and undo =>", encode(actual))
    print("PASS | synthetic evidence only | 5 queries + rejection + replay + undo")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command")
    commands.add_parser("demo", help="check the synthetic example in memory")
    actions = {"ingest": "append one evidence batch", "undo": "withdraw one batch",
               "show": "review all resolved states", "find": "query resolved tags",
               "effective": "current direct leaf tags for an adapter",
               "export": "raw active evidence including rejections, not for tag import",
               "backup": "private archive with history, not for tag import"}
    for name, help_text in actions.items():
        parser = commands.add_parser(name, help=help_text, description=help_text)
        parser.add_argument("state", type=Path, help="local JSON archive")
        if name == "ingest":
            parser.add_argument("input", type=Path, help="one JSONL evidence batch")
            parser.add_argument("--vocab", type=Path, help="terms JSON for new archives")
        elif name == "undo":
            parser.add_argument("batch")
        elif name == "export":
            parser.add_argument("--history", action="store_true",
                                help="include withdrawn batches and flags, no vocabulary")
        elif name == "effective":
            parser.add_argument("--out", type=Path, help="new JSON file (default stdout)")
        elif name == "backup":
            parser.add_argument("target", type=Path, help="new private archive file")
        elif name == "find":
            parser.add_argument("mode", choices=["asset", "overlap"])
            parser.add_argument("tags", nargs="+")
    cli.set_defaults(vocab=None)
    args = cli.parse_args()
    try:
        if args.command in (None, "demo"):
            demo()
        elif args.command in ("ingest", "undo"):
            print(encode(change(args)))
        else:
            archive = Archive.read(args.state)
            if args.command == "show":
                print(encode(review(archive)))
            elif args.command == "effective":
                snapshot = encode(effective(archive))
                if args.out is None:
                    print(snapshot)
                else:
                    save(args.out, snapshot + "\n")
            elif args.command == "backup":
                save(args.target, archive.dump())
            elif args.command == "find":
                print(encode(find(archive, args.mode, args.tags)))
            elif args.history:
                for name, batch in sorted(archive.batches.items()):
                    for row in records(batch):
                        print(encode({"withdrawn": name in archive.withdrawn, "evidence": row}))
            else:
                for row in records(archive.active()):
                    print(encode(row))
    except (OSError, ValueError, RecursionError) as error:
        cli.error(str(error))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
