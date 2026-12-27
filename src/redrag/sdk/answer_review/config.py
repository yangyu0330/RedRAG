"""Read explicitly selected, customer-local exports for 'watch'. No web-supplied paths."""

from contextlib import contextmanager, ExitStack
from datetime import date
import json
import os
from pathlib import Path
import re

from redrag.sdk.answer_privacy import LocalModel
from redrag.sdk.ledger import LocalError
from .cloud import OpenAIJudge
from .disclosure import DisclosureRule
from .fields import Field
from .linked import LinkedReview
from .narrative import PassageRule
from .review import Excerpt
from .sources import Manifest, ReferenceBook
from .table import Table


def _unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError
    return dict(pairs)


def _keys(obj, required, optional=()):
    if type(obj) is not dict or not set(required) <= obj.keys() <= set(required) | set(optional):
        raise ValueError


def _stamp(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _sibling(root, name, suffix, stamps):
    if (type(name) is not str or not re.fullmatch(r"[\w-]{1,100}" + re.escape(suffix), name)
            or (root/name).is_symlink()):
        raise ValueError
    path = (root/name).resolve(strict=True)
    if not path.is_file() or path.parent != root:
        raise ValueError
    stamps[path] = _stamp(path)
    return path


def _table(config, source, root, stamps, stack):
    _keys(config, ("file", "groups", "documents", "versions", "mapping", "fields", "rules"))
    mapping = config["mapping"]
    _keys(mapping, ("doc", "version", "group", "entity", "since", "until", "open_end"), ("priority",))
    if any(type(config[k]) is not list for k in ("fields", "groups", "rules")):
        raise ValueError
    fields, columns = [], []
    for field in config["fields"]:
        _keys(field, ("name", "label", "unit", "column"), ("aliases", "bound"))
        aliases = field.get("aliases", [])
        if type(aliases) is not list:
            raise ValueError
        fields.append(Field(field["name"], field["label"], field["unit"], tuple(aliases),
                            bound=field.get("bound", "exact")))
        columns.append((field["name"], field["column"]))
    table = Table(**mapping, columns=tuple(columns))
    book = stack.enter_context(ReferenceBook(project=source["project"], collection=source["collection"],
                                           groups=tuple(config["groups"])))
    docs, versions = config["documents"], config["versions"]
    if not all(type(n) is int and 1 <= n <= 1_000_000 for n in (docs, versions)):
        raise ValueError
    manifest = Manifest(source["revision"], None, (docs + 199)//200, docs, docs, versions, versions*len(fields))
    path = _sibling(root, config["file"], ".csv", stamps)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        book.sync(manifest, table.csv_pages(stream))
    return dict(book=book, fields=tuple(fields), rules=tuple(DisclosureRule(**r) for r in config["rules"]))


def _passages(path):
    with path.open(encoding="utf-8-sig") as f:
        for line in f:
            if len(line) > 100000:
                raise ValueError
            row = json.loads(line, object_pairs_hook=_unique)
            _keys(row, ("doc", "version", "chunk", "entity", "text"), ("group",))
            yield Excerpt((row["doc"], row["version"], row["chunk"]), row["entity"], row["text"], row.get("group"))


def _prose(cfg, root, stamps, allow_openai):
    _keys(cfg, ("file", "count", "provider", "max_calls"), ("local", "rules"))
    path = _sibling(root, cfg["file"], ".jsonl", stamps)
    if cfg["provider"] == "local" and not allow_openai:
        model = LocalModel(**cfg["local"])
    elif cfg["provider"] == "openai" and "local" not in cfg and allow_openai is True:
        model = OpenAIJudge(api_key=os.environ.get("OPENAI_API_KEY"), allow_external_processing=True)
    else:
        raise ValueError
    rules = cfg.get("rules", [])
    if type(rules) is not list:
        raise ValueError
    return dict(model=model, expected_count=cfg["count"], passages=_passages(path), max_calls=cfg["max_calls"],
                prose_rules=tuple(PassageRule(**rule) for rule in rules))


def _load(binding, location, allow_openai, stack):
    path = Path(location).resolve(strict=True)
    stamps = {path: _stamp(path)}
    if not path.is_file() or path.stat().st_size > 131072:
        raise ValueError
    spec = json.loads(path.read_text("utf-8-sig"), object_pairs_hook=_unique)
    _keys(spec, ("format", "project", "account", "identity", "collection", "revision", "entity",
                 "effective", "source_entity_field"), ("table", "prose"))
    if (spec["format"] != "redrag-local-review-1" or spec["project"] != binding.project._device.project_id
            or spec["account"] != binding.account or spec["identity"] != binding.current_identity()
            or (allow_openai and "prose" not in spec)):
        raise ValueError
    name = spec["source_entity_field"]
    if type(name) is not str or not name.strip() or len(name) > 128:
        raise ValueError

    def current():
        return all(_stamp(p) == state for p, state in stamps.items())

    options = {}
    if "table" in spec:
        options.update(_table(spec["table"], spec, path.parent, stamps, stack))
    if "prose" in spec:
        options.update(_prose(spec["prose"], path.parent, stamps, allow_openai))
    review = stack.enter_context(LinkedReview(
        project=spec["project"], collection=spec["collection"], revision=spec["revision"],
        subject=spec["identity"]["subject_id"], tenant_id=spec["identity"]["tenant_id"],
        entity=spec["entity"], effective=date.fromisoformat(spec["effective"]),
        source_entity=lambda row: binding.index.entity_key(row, name), source_check=current, **options))
    if not current():
        raise ValueError
    return review


@contextmanager
def from_file(binding, path, *, allow_openai=False):
    with ExitStack() as stack:
        try:
            review = _load(binding, path, allow_openai, stack)
        except Exception:
            raise LocalError("invalid_review_file") from None
        yield review
