import base64
import gzip
import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

VN_TZ = timezone(timedelta(hours=7))

DEFAULT_REPO = "thieulamlata112/leather-shoes-wms"
DEFAULT_BRANCH = "data-backup"
DEFAULT_PATH = "warehouse.db.gz"

_sync_lock = threading.Lock()

_status: Dict[str, Any] = {
    "enabled": False,
    "is_render": False,
    "state": "disabled",  # disabled | synced | syncing | error
    "last_synced_at": None,
    "last_pulled_at": None,
    "last_error": None,
    "last_reason": None,
    "repo": DEFAULT_REPO,
    "branch": DEFAULT_BRANCH,
    "path": DEFAULT_PATH,
    "commit_sha": None,
    "db_size_kb": 0.0,
    "gz_size_kb": 0.0,
    "sync_count": 0,
}

_last_remote_sha: Optional[str] = None
_last_pushed_hash: Optional[str] = None


def _now_vn_str() -> str:
    return datetime.now(VN_TZ).strftime("%H:%M:%S %d/%m/%Y")


def _get_token() -> str:
    return (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()


def _get_repo() -> str:
    return (os.environ.get("GITHUB_BACKUP_REPO") or DEFAULT_REPO).strip()


def _get_branch() -> str:
    return (os.environ.get("GITHUB_BACKUP_BRANCH") or DEFAULT_BRANCH).strip()


def _get_path() -> str:
    return (os.environ.get("GITHUB_BACKUP_PATH") or DEFAULT_PATH).strip()


def is_enabled() -> bool:
    return bool(_get_token())


def is_render() -> bool:
    return os.environ.get("RENDER", "").strip().lower() in ("true", "1", "yes")


def _github_request(method: str, endpoint: str, payload: Optional[dict] = None, timeout: int = 25):
    token = _get_token()
    url = f"https://api.github.com{endpoint}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "KingsMan-WMS-CloudSync/1.0",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", errors="ignore")
        except Exception:
            pass
        return e.code, {"error": err_body or str(e)}


def _verify_sqlite_file(path: str) -> bool:
    conn = None
    try:
        conn = sqlite3.connect(path, timeout=15)
        chk = conn.execute("PRAGMA integrity_check;").fetchone()
        if not chk or chk[0] != "ok":
            return False
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
        }
        return {"products", "transactions", "inventory"}.issubset(tables)
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _snapshot_db_bytes(db_path: str):
    """Tạo bản chụp nhất quán của SQLite bằng Online Backup API, kiểm tra toàn vẹn rồi nén gzip."""
    if not os.path.exists(db_path):
        raise FileNotFoundError(f"Không tìm thấy database: {db_path}")

    fd, tmp_path = tempfile.mkstemp(prefix="wms_snap_", suffix=".db")
    os.close(fd)
    src = None
    dst = None
    try:
        src = sqlite3.connect(db_path, timeout=30)
        dst = sqlite3.connect(tmp_path, timeout=30)
        src.backup(dst)
        dst.commit()
        chk = dst.execute("PRAGMA integrity_check;").fetchone()
        if not chk or chk[0] != "ok":
            raise RuntimeError(f"SQLite snapshot integrity_check failed: {chk}")
        dst.close()
        dst = None
        src.close()
        src = None

        with open(tmp_path, "rb") as f:
            raw_bytes = f.read()
        gz_bytes = gzip.compress(raw_bytes, compresslevel=6)
        raw_hash = hashlib.sha256(raw_bytes).hexdigest()
        return raw_bytes, gz_bytes, raw_hash
    finally:
        for c in (dst, src):
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def _ensure_backup_branch(repo: str, branch: str, initial_gz_b64: Optional[str] = None) -> bool:
    """Đảm bảo nhánh lưu trữ dữ liệu (data-backup) đã tồn tại. Nếu chưa có sẽ tạo nhánh riêng sạch sẽ."""
    status, _ = _github_request("GET", f"/repos/{repo}/git/ref/heads/{branch}")
    if status == 200:
        return True
    if status != 404:
        raise RuntimeError(f"Không thể kiểm tra nhánh '{branch}' trên GitHub (HTTP {status}).")

    # Tạo nhánh orphan sạch sẽ chỉ chứa dữ liệu backup (không đụng nhánh main)
    readme_text = (
        "# KingsMan WMS Cloud Backup Branch\n\n"
        "Nhánh này được hệ thống tự động sử dụng để lưu trữ dữ liệu `warehouse.db.gz`.\n"
        "Không gộp (merge) nhánh này vào `main`.\n"
    )
    st_r, blob_r = _github_request(
        "POST",
        f"/repos/{repo}/git/blobs",
        {"content": readme_text, "encoding": "utf-8"},
    )
    if st_r not in (200, 201):
        raise RuntimeError(f"Lỗi tạo blob README cho nhánh '{branch}': HTTP {st_r} {blob_r}")

    tree_entries = [
        {"path": "README.md", "mode": "100644", "type": "blob", "sha": blob_r["sha"]}
    ]

    if initial_gz_b64:
        st_db, blob_db = _github_request(
            "POST",
            f"/repos/{repo}/git/blobs",
            {"content": initial_gz_b64, "encoding": "base64"},
        )
        if st_db not in (200, 201):
            raise RuntimeError(f"Lỗi tạo blob DB khởi tạo: HTTP {st_db} {blob_db}")
        tree_entries.append(
            {"path": _get_path(), "mode": "100644", "type": "blob", "sha": blob_db["sha"]}
        )

    st_t, tree = _github_request("POST", f"/repos/{repo}/git/trees", {"tree": tree_entries})
    if st_t not in (200, 201):
        raise RuntimeError(f"Lỗi tạo tree cho nhánh '{branch}': HTTP {st_t} {tree}")

    st_c, commit = _github_request(
        "POST",
        f"/repos/{repo}/git/commits",
        {
            "message": f"init: khởi tạo nhánh sao lưu dữ liệu Cloud ({_now_vn_str()})",
            "tree": tree["sha"],
            "parents": [],
        },
    )
    if st_c not in (200, 201):
        raise RuntimeError(f"Lỗi tạo commit khởi tạo nhánh '{branch}': HTTP {st_c} {commit}")

    st_ref, ref_res = _github_request(
        "POST",
        f"/repos/{repo}/git/refs",
        {"ref": f"refs/heads/{branch}", "sha": commit["sha"]},
    )
    if st_ref not in (200, 201, 422):
        raise RuntimeError(f"Lỗi tạo nhánh '{branch}': HTTP {st_ref} {ref_res}")
    return True


def _fetch_remote_file_meta(repo: str, branch: str, path: str):
    status, data = _github_request("GET", f"/repos/{repo}/contents/{path}?ref={branch}")
    if status == 200 and isinstance(data, dict):
        return data
    if status == 404:
        return None
    raise RuntimeError(f"Lỗi đọc metadata từ GitHub (HTTP {status}): {data}")


def _refresh_base_status():
    _status["enabled"] = is_enabled()
    _status["is_render"] = is_render()
    _status["repo"] = _get_repo()
    _status["branch"] = _get_branch()
    _status["path"] = _get_path()


def pull_from_cloud(db_path: str) -> Dict[str, Any]:
    """Tải bản dữ liệu mới nhất từ nhánh data-backup về máy chủ khi khởi động."""
    global _last_remote_sha, _last_pushed_hash
    with _sync_lock:
        _refresh_base_status()
        if not is_enabled():
            _status["state"] = "disabled"
            _status["last_error"] = None
            return dict(_status)

        repo = _get_repo()
        branch = _get_branch()
        path = _get_path()

        try:
            meta = _fetch_remote_file_meta(repo, branch, path)
            if meta is None:
                print(f"[CloudSync] Chưa có bản sao lưu trên {repo}@{branch}/{path}. Đang khởi tạo từ dữ liệu hiện có...")
                if os.path.exists(db_path):
                    raw_bytes, gz_bytes, raw_hash = _snapshot_db_bytes(db_path)
                    gz_b64 = base64.b64encode(gz_bytes).decode("ascii")
                    _ensure_backup_branch(repo, branch, initial_gz_b64=gz_b64)
                    # Kiểm tra lại meta để lấy sha mới nhất (trường hợp nhánh đã có nhưng chưa có file)
                    meta_after = _fetch_remote_file_meta(repo, branch, path)
                    if meta_after is None:
                        st_put, put_res = _github_request(
                            "PUT",
                            f"/repos/{repo}/contents/{path}",
                            {
                                "message": f"init: sao lưu bản dữ liệu đầu tiên ({_now_vn_str()})",
                                "content": gz_b64,
                                "branch": branch,
                            },
                        )
                        if st_put not in (200, 201):
                            raise RuntimeError(f"HTTP {st_put}: {put_res}")
                        _last_remote_sha = put_res.get("content", {}).get("sha")
                        _status["commit_sha"] = put_res.get("commit", {}).get("sha")
                    else:
                        _last_remote_sha = meta_after.get("sha")
                    _last_pushed_hash = raw_hash
                    _status["db_size_kb"] = round(len(raw_bytes) / 1024.0, 1)
                    _status["gz_size_kb"] = round(len(gz_bytes) / 1024.0, 1)
                    _status["state"] = "synced"
                    _status["last_synced_at"] = _now_vn_str()
                    _status["last_reason"] = "Khởi tạo Cloud Backup"
                    _status["last_error"] = None
                    print(f"[CloudSync] Đã khởi tạo Cloud Backup thành công ({_status['gz_size_kb']} KB).")
                return dict(_status)

            sha = meta.get("sha")
            b64_content = (meta.get("content") or "").replace("\n", "").strip()
            if not b64_content and sha:
                # Fallback Git Blobs API cho file > 1MB (hỗ trợ lên tới 100MB)
                st_blob, blob_data = _github_request("GET", f"/repos/{repo}/git/blobs/{sha}")
                if st_blob != 200:
                    raise RuntimeError(f"Không thể tải blob dữ liệu từ GitHub (HTTP {st_blob}).")
                b64_content = (blob_data.get("content") or "").replace("\n", "").strip()

            if not b64_content:
                raise RuntimeError("Dữ liệu sao lưu trên GitHub bị trống.")

            gz_bytes = base64.b64decode(b64_content)
            raw_bytes = gzip.decompress(gz_bytes)

            tmp_restore = f"{db_path}.cloud_restore.tmp"
            with open(tmp_restore, "wb") as f:
                f.write(raw_bytes)

            if not _verify_sqlite_file(tmp_restore):
                os.remove(tmp_restore)
                raise RuntimeError("File sao lưu trên Cloud không vượt qua kiểm tra toàn vẹn SQLite.")

            # Xóa các file WAL/SHM cũ nếu tồn tại để tránh xung đột với DB vừa khôi phục
            for suffix in ("-wal", "-shm"):
                sidecar = db_path + suffix
                if os.path.exists(sidecar):
                    try:
                        os.remove(sidecar)
                    except Exception:
                        pass

            os.replace(tmp_restore, db_path)
            _last_remote_sha = sha
            _last_pushed_hash = hashlib.sha256(raw_bytes).hexdigest()
            _status["db_size_kb"] = round(len(raw_bytes) / 1024.0, 1)
            _status["gz_size_kb"] = round(len(gz_bytes) / 1024.0, 1)
            _status["state"] = "synced"
            now_str = _now_vn_str()
            _status["last_pulled_at"] = now_str
            _status["last_synced_at"] = now_str
            _status["last_reason"] = "Khôi phục từ Cloud khi khởi động"
            _status["last_error"] = None
            print(f"[CloudSync] Khôi phục dữ liệu Cloud thành công từ {repo}@{branch} ({_status['db_size_kb']} KB).")
            return dict(_status)
        except Exception as e:
            _status["state"] = "error"
            _status["last_error"] = str(e)
            print(f"[CloudSync] LỖI khôi phục từ Cloud: {e}")
            return dict(_status)


def push_to_cloud(db_path: str, reason: str = "Cập nhật dữ liệu", force: bool = False) -> Dict[str, Any]:
    """Đẩy ngay bản chụp SQLite mới nhất lên nhánh data-backup trên GitHub (có tự động thử lại nếu trùng SHA)."""
    global _last_remote_sha, _last_pushed_hash
    with _sync_lock:
        _refresh_base_status()
        if not is_enabled():
            _status["state"] = "disabled"
            return {"enabled": False, "synced": False, "status": dict(_status)}

        repo = _get_repo()
        branch = _get_branch()
        path = _get_path()
        _status["state"] = "syncing"

        try:
            raw_bytes, gz_bytes, raw_hash = _snapshot_db_bytes(db_path)
            if not force and _last_pushed_hash == raw_hash and _last_remote_sha:
                _status["state"] = "synced"
                _status["last_error"] = None
                return {"enabled": True, "synced": True, "skipped": True, "status": dict(_status)}

            gz_b64 = base64.b64encode(gz_bytes).decode("ascii")
            _ensure_backup_branch(repo, branch)

            last_err = None
            for attempt in range(3):
                if not _last_remote_sha or attempt > 0:
                    meta = _fetch_remote_file_meta(repo, branch, path)
                    _last_remote_sha = meta.get("sha") if meta else None

                payload = {
                    "message": f"sync: {reason} ({_now_vn_str()})",
                    "content": gz_b64,
                    "branch": branch,
                }
                if _last_remote_sha:
                    payload["sha"] = _last_remote_sha

                st, res = _github_request("PUT", f"/repos/{repo}/contents/{path}", payload)
                if st in (200, 201):
                    _last_remote_sha = res.get("content", {}).get("sha")
                    _last_pushed_hash = raw_hash
                    _status["commit_sha"] = res.get("commit", {}).get("sha")
                    _status["db_size_kb"] = round(len(raw_bytes) / 1024.0, 1)
                    _status["gz_size_kb"] = round(len(gz_bytes) / 1024.0, 1)
                    _status["state"] = "synced"
                    _status["last_synced_at"] = _now_vn_str()
                    _status["last_reason"] = reason
                    _status["last_error"] = None
                    _status["sync_count"] = int(_status.get("sync_count", 0)) + 1
                    print(f"[CloudSync] Đã lưu Cloud ({reason}) -> {_status['commit_sha'][:7] if _status['commit_sha'] else 'ok'}")
                    return {"enabled": True, "synced": True, "status": dict(_status)}

                if st in (409, 422):
                    # Conflict SHA -> lấy lại SHA mới và thử lại
                    _last_remote_sha = None
                    last_err = f"HTTP {st}: {res}"
                    continue

                last_err = f"HTTP {st}: {res}"
                break

            raise RuntimeError(last_err or "Không thể đẩy dữ liệu lên GitHub.")
        except Exception as e:
            _status["state"] = "error"
            _status["last_error"] = str(e)
            print(f"[CloudSync] LỖI đẩy dữ liệu lên Cloud ({reason}): {e}")
            return {"enabled": True, "synced": False, "error": str(e), "status": dict(_status)}


def get_status(db_path: str) -> Dict[str, Any]:
    _refresh_base_status()
    out = dict(_status)
    if os.path.exists(db_path) and not out.get("db_size_kb"):
        try:
            out["db_size_kb"] = round(os.path.getsize(db_path) / 1024.0, 1)
        except Exception:
            pass
    return out
