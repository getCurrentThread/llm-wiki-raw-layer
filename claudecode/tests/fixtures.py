import json
import tempfile
import uuid
from pathlib import Path
from rawlayer.capture import paths

paths.DATA_PARENT = Path(tempfile.gettempdir())
CID, MID = "session-one", "message-one"


def row(uuid=MID, text="synthetic deployment", **extra):
    return {"session": CID, "agent": "", "uuid": uuid, "parent": "", "n": 0, "ts": "2024-10-01T00:00:00.000Z",
            "role": "user", "cwd": "/synthetic/project", "branch": "main", "model": "", "text": text, "tools": [],
            "from": "transcript", **extra}


class Fixture:
    def __init__(self):
        self.base = Path(tempfile.mkdtemp(prefix="cc-test-"))
        self.root, self.data_root = self.base / "archive", self.base / "data"
        self.root.mkdir()
        self.data_root.mkdir()
        self.config_path = self.base / "config.json"
        self.config_path.write_text(json.dumps({"v": 1, "impl": "claude", "data_root": str(self.data_root),
                                                "sources": {"cc_archive": str(self.root)}}), encoding="utf-8")
        self.write({CID: [[row()]]})

    def save(self, path, value):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(json.dumps(value), encoding="utf-8")

    def write(self, containers):
        man = {"version": 1, "generation": uuid.uuid4().hex, "files": {}, "containers": {}}
        for cid, partitions in containers.items():
            rels = [f"exports/{cid}/20241001T000000{i:06d}Z.json" for i in range(len(partitions))]
            for rel, rows in zip(rels, partitions):
                self.save(rel, {"container": cid, "rows": rows, "rowCount": len(rows)})
            man["containers"][cid] = {"id": cid, "kind": "session", "session": cid, "agent": "",
                                      "project": "synthetic", "files": rels}
        self.save("manifest.json", man)
        return man
