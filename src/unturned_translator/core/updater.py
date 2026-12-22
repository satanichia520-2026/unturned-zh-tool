"""Lightweight GitHub Releases update checker using Python stdlib only."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
import ssl
from typing import Any
import urllib.error
import urllib.request

GITHUB_OWNER = "satanichia520-2026"
GITHUB_REPO = "unturned-zh-tool"
RELEASES_LATEST_API = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases"

_VERSION_NUM_RE = re.compile(r"\d+")


@dataclass(frozen=True, slots=True)
class UpdateInfo:
    current_version: str
    latest_version: str
    tag_name: str
    release_name: str
    published_at: str
    release_notes: str
    html_url: str
    download_url: str
    has_update: bool


def normalize_version_text(raw: str) -> str:
    text = (raw or "").strip()
    if text.lower().startswith("v"):
        text = text[1:].strip()
    return text


def parse_version_tuple(raw: str) -> tuple[int, ...]:
    """Parse semantic version string like 'v1.6.0' or '1.10.2-rc1' into integer tuple."""
    cleaned = normalize_version_text(raw)
    core = cleaned.split("-", 1)[0].split("+", 1)[0]
    nums = [int(m.group(0)) for m in _VERSION_NUM_RE.finditer(core)]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    """Return True strictly when ``latest`` is greater than ``current``."""
    lv = parse_version_tuple(latest)
    cv = parse_version_tuple(current)
    max_len = max(len(lv), len(cv))
    lv_padded = lv + (0,) * (max_len - len(lv))
    cv_padded = cv + (0,) * (max_len - len(cv))
    return lv_padded > cv_padded


def parse_github_release_payload(payload: dict[str, Any], current_version: str) -> UpdateInfo:
    """Build UpdateInfo from a GitHub Releases API JSON object."""
    tag_name = str(payload.get("tag_name") or "").strip()
    latest_ver = normalize_version_text(tag_name)
    if not latest_ver:
        raise ValueError("GitHub Release 响应中缺少版本号 (tag_name)。")

    cur_ver = normalize_version_text(current_version)
    release_name = str(payload.get("name") or "").strip() or tag_name
    raw_date = str(payload.get("published_at") or "").strip()
    published_at = raw_date[:10] if len(raw_date) >= 10 else raw_date
    release_notes = str(payload.get("body") or "").strip()
    html_url = str(payload.get("html_url") or "").strip() or RELEASES_PAGE_URL

    download_url = html_url
    assets = payload.get("assets")
    if isinstance(assets, list):
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "").lower()
            url = str(asset.get("browser_download_url") or "").strip()
            if name.endswith(".exe") and url:
                download_url = url
                break

    return UpdateInfo(
        current_version=cur_ver,
        latest_version=latest_ver,
        tag_name=tag_name or f"v{latest_ver}",
        release_name=release_name,
        published_at=published_at,
        release_notes=release_notes,
        html_url=html_url,
        download_url=download_url,
        has_update=is_newer_version(latest_ver, cur_ver),
    )


def check_latest_release(
    current_version: str,
    *,
    api_url: str = RELEASES_LATEST_API,
    timeout: float = 8.0,
) -> UpdateInfo:
    """Query GitHub Releases API for the latest stable release."""
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"unturned-zh-tool/{normalize_version_text(current_version)}",
        },
    )
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise RuntimeError("仓库暂未找到正式 Release 版本。") from exc
        if exc.code == 403:
            raise RuntimeError("GitHub API 请求频率受限，请稍后再试或直接打开 Release 页面查看。") from exc
        raise RuntimeError(f"GitHub 返回 HTTP {exc.code} 错误，请稍后重试。") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接 GitHub（{exc.reason}），请检查网络或代理设置。") from exc
    except TimeoutError as exc:
        raise RuntimeError("连接 GitHub 超时，请检查网络或代理设置。") from exc
    except OSError as exc:
        raise RuntimeError(f"网络请求失败：{exc}") from exc

    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError("解析 GitHub 版本信息失败（JSON 格式无效）。") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("GitHub 返回的数据格式异常。")
    return parse_github_release_payload(payload, current_version)
