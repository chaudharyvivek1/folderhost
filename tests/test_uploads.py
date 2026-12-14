"""Phase 14: resumable uploads that cannot interleave.

A chunk declares the offset it belongs at, the destination is written once by
``os.replace``, and a restart can say what was abandoned.

Run with: pytest -q
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import pytest

from folderhost import uploads
from folderhost.uploads import UploadError, UploadStore

BODY = b"the quick brown fox jumps over the lazy dog\n" * 40


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    box = tmp_path / "box"
    box.mkdir()
    yield box
    uploads.forget(box)          # keep the registry out of the next test


@pytest.fixture()
def store(root: Path) -> UploadStore:
    return UploadStore(root)


# --------------------------------------------------------------------------- #
# the happy path
# --------------------------------------------------------------------------- #
def test_an_upload_arrives_in_three_chunks(store, root):
    started = store.begin("big.bin", size=len(BODY), sha256=digest(BODY))
    assert started["offset"] == 0 and started["upload_id"]
    assert started["path"] == "big.bin"

    third = len(BODY) // 3
    pieces = [BODY[:third], BODY[third: 2 * third], BODY[2 * third:]]
    offset = 0
    for piece in pieces:
        result = store.chunk(started["upload_id"], offset, piece)
        offset = result["offset"]
        assert result["received"] == offset
    assert offset == len(BODY)
    assert result["complete"] is True

    done = store.finish(started["upload_id"])
    assert done == {"path": "big.bin", "bytes": len(BODY),
                    "sha256": digest(BODY)}
    assert (root / "big.bin").read_bytes() == BODY


def test_nothing_is_at_the_destination_until_finish(store, root):
    started = store.begin("big.bin", size=len(BODY))
    store.chunk(started["upload_id"], 0, BODY[:100])
    assert not (root / "big.bin").exists()
    temps = list((root / ".folderhost-tmp" / "uploads").glob("*.part"))
    assert len(temps) == 1 and temps[0].stat().st_size == 100


def test_an_upload_without_a_declared_size_or_hash_still_finishes(store, root):
    started = store.begin("notes.txt")
    store.chunk(started["upload_id"], 0, b"hello ")
    store.chunk(started["upload_id"], 6, b"world")
    done = store.finish(started["upload_id"])
    assert done["bytes"] == 11 and done["sha256"] == digest(b"hello world")
    assert (root / "notes.txt").read_bytes() == b"hello world"


def test_a_finished_upload_is_no_longer_pending(store):
    started = store.begin("x.bin", size=3)
    store.chunk(started["upload_id"], 0, b"abc")
    store.finish(started["upload_id"])
    assert store.list_pending() == []
    with pytest.raises(UploadError):
        store.finish(started["upload_id"])


def test_finish_replaces_an_existing_file_atomically(store, root):
    (root / "report.txt").write_text("old", encoding="utf-8")
    started = store.begin("report.txt", size=len(BODY), sha256=digest(BODY))
    store.chunk(started["upload_id"], 0, BODY)
    assert (root / "report.txt").read_text(encoding="utf-8") == "old"
    store.finish(started["upload_id"])
    assert (root / "report.txt").read_bytes() == BODY


def test_a_nested_destination_gets_its_parents(store, root):
    started = store.begin("deep/nest/data.bin", size=2)
    store.chunk(started["upload_id"], 0, b"ok")
    store.finish(started["upload_id"])
    assert (root / "deep" / "nest" / "data.bin").read_bytes() == b"ok"


# --------------------------------------------------------------------------- #
# offsets: a chunk that does not belong is refused
# --------------------------------------------------------------------------- #
def test_an_offset_that_does_not_match_is_refused_naming_both(store):
    started = store.begin("big.bin", size=len(BODY))
    store.chunk(started["upload_id"], 0, BODY[:100])
    with pytest.raises(UploadError) as caught:
        store.chunk(started["upload_id"], 50, BODY[50:150])
    message = str(caught.value)
    assert "50" in message and "100" in message       # both numbers, named
    assert caught.value.code == "offset"               # what a route maps to 409
    assert store.stat(started["upload_id"])["offset"] == 100


def test_an_offset_past_the_end_is_refused_too(store):
    started = store.begin("big.bin", size=len(BODY))
    with pytest.raises(UploadError):
        store.chunk(started["upload_id"], 10, b"x")
    assert store.stat(started["upload_id"])["offset"] == 0


def test_two_senders_cannot_interleave(store, root):
    """The whole point: the second chunk at the same offset loses."""
    started = store.begin("race.bin")
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    def send(payload: bytes, tag: str) -> None:
        barrier.wait(5)
        try:
            store.chunk(started["upload_id"], 0, payload)
            outcomes.append(tag)
        except UploadError:
            outcomes.append(f"{tag}-refused")

    threads = [threading.Thread(target=send, args=(b"a" * 500, "first")),
               threading.Thread(target=send, args=(b"b" * 700, "second"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert len([o for o in outcomes if not o.endswith("refused")]) == 1
    stored = store.stat(started["upload_id"])["offset"]
    assert stored in (500, 700)
    store.finish(started["upload_id"])
    assert (root / "race.bin").stat().st_size == stored


# --------------------------------------------------------------------------- #
# sizes and hashes: verified before anything is published
# --------------------------------------------------------------------------- #
def test_a_chunk_that_overruns_the_declared_size_is_refused(store):
    started = store.begin("small.bin", size=10)
    with pytest.raises(UploadError) as caught:
        store.chunk(started["upload_id"], 0, b"x" * 11)
    assert "10" in str(caught.value)
    assert store.stat(started["upload_id"])["offset"] == 0


def test_a_short_file_cannot_be_finished(store, root):
    started = store.begin("short.bin", size=100)
    store.chunk(started["upload_id"], 0, b"x" * 40)
    with pytest.raises(UploadError) as caught:
        store.finish(started["upload_id"])
    message = str(caught.value)
    assert "100" in message and "40" in message
    assert caught.value.code == "size"
    assert not (root / "short.bin").exists()           # destination untouched
    # the partial upload is still there, so the rest can be sent
    assert store.stat(started["upload_id"])["offset"] == 40
    store.chunk(started["upload_id"], 40, b"y" * 60)
    assert store.finish(started["upload_id"])["bytes"] == 100


def test_a_wrong_hash_leaves_the_destination_alone(store, root):
    (root / "out.bin").write_bytes(b"do not touch me")
    started = store.begin("out.bin", size=len(BODY), sha256="0" * 64)
    store.chunk(started["upload_id"], 0, BODY)
    with pytest.raises(UploadError) as caught:
        store.finish(started["upload_id"])
    message = str(caught.value)
    assert digest(BODY) in message and "0" * 64 in message
    assert caught.value.code == "hash"
    assert (root / "out.bin").read_bytes() == b"do not touch me"
    assert store.stat(started["upload_id"])["offset"] == len(BODY)


def test_a_malformed_hash_is_refused_at_begin(store):
    with pytest.raises(UploadError):
        store.begin("x.bin", sha256="not-a-hash")


def test_a_negative_size_is_refused(store):
    with pytest.raises(UploadError):
        store.begin("x.bin", size=-1)


# --------------------------------------------------------------------------- #
# the jail
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("bad", [
    "../escape.txt",
    "../../etc/passwd",
    "/etc/passwd",
    "sub/../../escape.txt",
])
def test_a_traversal_path_is_refused(store, root, bad):
    with pytest.raises(UploadError) as caught:
        store.begin(bad)
    assert caught.value.code == "path"
    assert not (root.parent / "escape.txt").exists()
    assert store.list_pending() == []


def test_the_temp_area_is_not_a_destination(store):
    with pytest.raises(UploadError):
        store.begin(".folderhost-tmp/uploads/inside.part")


def test_a_nul_byte_in_a_path_is_refused(store):
    with pytest.raises(UploadError):
        store.begin("bad\x00name")


def test_a_directory_is_not_a_destination(store, root):
    (root / "adir").mkdir()
    with pytest.raises(UploadError):
        store.begin("adir")


# --------------------------------------------------------------------------- #
# abort
# --------------------------------------------------------------------------- #
def test_an_aborted_upload_leaves_nothing_behind(store, root):
    started = store.begin("gone.bin", size=len(BODY))
    store.chunk(started["upload_id"], 0, BODY[:200])
    result = store.abort(started["upload_id"])
    assert result["aborted"] is True and result["bytes_discarded"] == 200
    assert store.list_pending() == []
    assert not (root / "gone.bin").exists()
    assert list((root / ".folderhost-tmp" / "uploads").glob("*.part")) == []
    with pytest.raises(UploadError):
        store.stat(started["upload_id"])
    with pytest.raises(UploadError):
        store.abort(started["upload_id"])


def test_an_unknown_upload_is_an_error(store):
    with pytest.raises(UploadError) as caught:
        store.chunk("deadbeefdeadbeef", 0, b"x")
    assert caught.value.code == "unknown"           # what a route maps to 404
    with pytest.raises(UploadError):
        store.finish("deadbeefdeadbeef")


def test_a_chunk_must_be_bytes(store):
    started = store.begin("x.bin")
    with pytest.raises(UploadError):
        store.chunk(started["upload_id"], 0, "a string")     # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# a restart
# --------------------------------------------------------------------------- #
def test_a_restart_reports_the_pending_upload(root):
    started = uploads.begin(root, "survivor.bin", size=len(BODY))
    uploads.chunk(root, started["upload_id"], 0, BODY[:120])

    uploads.forget(root)                     # the process goes away
    pending = uploads.list_pending(root)     # a new one reads the manifest

    assert len(pending) == 1
    entry = pending[0]
    assert entry["upload_id"] == started["upload_id"]
    assert entry["path"] == "survivor.bin"
    assert entry["offset"] == 120            # the temp file is the truth
    assert entry["size"] == len(BODY)

    # and it can be resumed by the new process
    uploads.chunk(root, entry["upload_id"], entry["offset"], BODY[120:])
    done = uploads.finish(root, entry["upload_id"])
    assert done["bytes"] == len(BODY)
    assert (root / "survivor.bin").read_bytes() == BODY
    assert uploads.list_pending(root) == []


def test_a_restart_trusts_the_file_over_the_manifest(root):
    """A crash between the write and the manifest update must not wedge it."""
    started = uploads.begin(root, "crash.bin")
    uploads.chunk(root, started["upload_id"], 0, b"12345")
    manifest = root / ".folderhost-tmp" / "uploads" / "manifest.json"
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["uploads"][0]["offset"] = 2          # a stale record
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    uploads.forget(root)
    assert uploads.list_pending(root)[0]["offset"] == 5
    uploads.chunk(root, started["upload_id"], 5, b"6789")
    assert uploads.finish(root, started["upload_id"])["bytes"] == 9


def test_the_manifest_lists_only_real_temp_files(root):
    started = uploads.begin(root, "ghost.bin")
    uploads.chunk(root, started["upload_id"], 0, b"abc")
    (root / ".folderhost-tmp" / "uploads" / f"{started['upload_id']}.part").unlink()
    uploads.forget(root)
    assert uploads.list_pending(root) == []


# --------------------------------------------------------------------------- #
# abandoned uploads are pruned
# --------------------------------------------------------------------------- #
def test_an_abandoned_upload_is_pruned_after_the_ttl(root):
    store = UploadStore(root, ttl_s=60)
    started = store.begin("forgotten.bin")
    store.chunk(started["upload_id"], 0, b"abc")

    manifest = root / ".folderhost-tmp" / "uploads" / "manifest.json"
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["uploads"][0]["updated_at"] -= 120   # nobody touched it for two TTLs
    manifest.write_text(json.dumps(raw), encoding="utf-8")

    again = UploadStore(root, ttl_s=60)
    assert again.list_pending() == []
    assert list((root / ".folderhost-tmp" / "uploads").glob("*.part")) == []


def test_a_recent_upload_is_not_pruned(root):
    store = UploadStore(root, ttl_s=60)
    started = store.begin("fresh.bin")
    store.chunk(started["upload_id"], 0, b"abc")
    assert len(UploadStore(root, ttl_s=60).list_pending()) == 1


# --------------------------------------------------------------------------- #
# the module-level API the routes will call
# --------------------------------------------------------------------------- #
def test_the_module_api_round_trip(root):
    started = uploads.begin(root, "api.bin", size=6, sha256=digest(b"abcdef"))
    assert set(started) >= {"upload_id", "offset"}
    assert started["offset"] == 0
    assert uploads.chunk(root, started["upload_id"], 0, b"abc")["offset"] == 3
    assert uploads.chunk(root, started["upload_id"], 3, b"def")["received"] == 6
    assert uploads.stat(root, started["upload_id"])["offset"] == 6
    done = uploads.finish(root, started["upload_id"])
    assert set(done) >= {"path", "bytes", "sha256"}
    assert done["path"] == "api.bin" and done["bytes"] == 6
    assert done["sha256"] == digest(b"abcdef")


def test_the_module_api_shares_one_store_per_root(root):
    a = uploads.begin(root, "one.bin")
    assert uploads.stat(root, a["upload_id"])["path"] == "one.bin"
    uploads.abort(root, a["upload_id"])
    assert uploads.list_pending(root) == []


def test_the_state_lives_under_the_tmp_dir(root):
    uploads.begin(root, "x.bin")
    manifest = root / ".folderhost-tmp" / "uploads" / "manifest.json"
    assert manifest.is_file()
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    assert raw["uploads"][0]["path"] == "x.bin"
