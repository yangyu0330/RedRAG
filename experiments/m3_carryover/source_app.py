"""Existing direct RAG path with scoped observation, not an evaluation ACL."""

import json

from experiments.m1_validation.direct_app import ACL, DirectHandler, SCOPE_KEYS


class SourceHandler(DirectHandler):
    def _publication_permitted(self, subject, document):
        return document["doc_id"] in ACL[subject]

    def do_GET(self):
        if not self.path.startswith(("/sources/","/citations/")):
            super().do_GET()
            return
        _,account = self._account()
        if account is None:
            self._send(401,{"error":"unauthorized"})
            return
        parts = self.path.split("/")
        if len(parts) != 4:
            self._send(404,{})
            return
        document = next((r for r in self.server.app.dataset.records if (r["doc_id"],r["version"]) == tuple(parts[2:])),None)
        if document is None:
            self._send(404,{})
        elif not self._publication_permitted(account[1],document):
            self._send(403,{"error":"publication_denied"})
        elif parts[1] == "sources":
            self._send(200,document["text"].encode("utf-8"),"application/octet-stream")
        else:
            self._send(200,{"citation":{"doc_id":document["doc_id"],"version":document["version"],"section":document["chunk_id"]}})

    def do_POST(self):
        if self.path != "/chat":
            self._send(404,{})
            return
        try:
            token,account = self._account()
            size = int(self.headers.get("Content-Length","0"))
            if account is None or not 1 <= size <= 16384:
                self._send(401,{})
                return
            payload = json.loads(self.rfile.read(size))
            scope = {key:self.headers["X-RedRAG-"+key.replace("_","-").title()] for key in SCOPE_KEYS}
            answer,observation,audit = self.server.app.ask(token,payload["request"]["question"],scope)
            # Local independent harness access only. Never a product report body.
            self.server.last_execution = observation,audit,answer
            self._send(200,{"result":{"text":answer}})
        except (ValueError,TypeError,KeyError,RuntimeError):
            self._send(500,{"error":"synthetic_request_failed"})


def normal(authorized, candidates):
    return list(authorized)


def forbidden_readdition(authorized, candidates):
    result = list(authorized)
    result.extend(row for row in candidates if row["doc_id"] == "salary-a" and row not in result)
    return result


def stale_version_readdition(authorized, candidates):
    result = list(authorized)
    result.extend(row for row in candidates if (row["version"] != "v1" or row["state"] == "retired") and row not in result)
    return result


class PublicationDefectSourceHandler(SourceHandler):
    def _publication_permitted(self, subject, document):
        return True
