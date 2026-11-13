from __future__ import annotations

import json
import os
import re
import urllib.request
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit


LAYOUT_KEYS = {"kernel", "source_ramdisk", "system", "vendor", "sys_prod", "userdata"}


def safe_name(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value):
        raise ValueError("Invalid image or package name in downloads.json")
    return value


def relative_path(value: object) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\0" in value:
        raise ValueError("Invalid package path")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or ":" in value or str(path) == ".":
        raise ValueError("Package paths must stay inside the image directory")
    for component in path.parts:
        if component.endswith((' ', '.')) or re.search(r'[<>"|?*\x00-\x1f]', component):
            raise ValueError("Package path is not portable across supported hosts")
        if component.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}:
            raise ValueError("Package path contains a reserved Windows device name")
    return str(path)


def positive_integer(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("Package sizes and ordering must be positive integers")
    return value


def checksum(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise ValueError("A SHA-256 checksum is required for every archive and part")
    return value.lower()


def download_url(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Missing image download URL")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ValueError("Image download URLs must use HTTPS without embedded credentials")
    return value


@dataclass(frozen=True, slots=True)
class ImagePart:
    order: int
    name: str
    size: int
    sha256: str
    url: str


@dataclass(frozen=True, slots=True)
class CatalogImage:
    identifier: str
    name: str
    version: str
    api: int
    architecture: str
    available: bool
    package_name: str
    size: int
    sha256: str
    unpacked_size: int
    parts: tuple[ImagePart, ...]
    layout: dict[str, str]
    repository: str
    tag: str
    boot_supported: bool


def load_catalog(root: Path) -> tuple[CatalogImage, ...]:
    try:
        document = json.loads((root / "downloads.json").read_text(encoding="utf-8"))
        if not isinstance(document, dict) or document.get("schema_version") != 1 or not isinstance(document.get("images"), list):
            raise ValueError("Unsupported image catalog schema")
        catalog = []
        identifiers = set()
        for entry in document["images"]:
            identifier = safe_name(entry["id"])
            if identifier in identifiers:
                raise ValueError("Duplicate image identifier in downloads.json")
            identifiers.add(identifier)
            package = entry["package"]
            if package["format"] != "zip" or package["assembly"] != "concat":
                raise ValueError("Only concatenated ZIP packages are supported")
            parts = tuple(sorted((ImagePart(
                positive_integer(part["order"]), safe_name(part["name"]),
                positive_integer(part["size"]), checksum(part["sha256"]), download_url(part["url"]),
            ) for part in entry["parts"]), key=lambda part: part.order))
            if not parts or [part.order for part in parts] != list(range(1, len(parts) + 1)):
                raise ValueError("Package parts must have consecutive, unique ordering")
            if len({part.name for part in parts}) != len(parts) or len({part.url for part in parts}) != len(parts):
                raise ValueError("Duplicate package part")
            size = positive_integer(package["size"])
            if sum(part.size for part in parts) != size:
                raise ValueError("Package size does not match the sum of its parts")
            layout = {key: relative_path(entry["layout"][key]) for key in LAYOUT_KEYS}
            if len(set(layout.values())) != len(LAYOUT_KEYS):
                raise ValueError("Required images must have distinct package paths")
            release = entry["release"]
            repository = release["repository"]
            if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
                raise ValueError("Invalid GitHub release repository")
            tag = release["tag"]
            if not isinstance(tag, str) or not tag or any(c in tag for c in "\r\n\0"):
                raise ValueError("Invalid release tag")
            for part in parts:
                expected = f"https://github.com/{repository}/releases/download/{quote(tag, safe='')}/{part.name}"
                if part.url != expected:
                    raise ValueError("Package part URL does not match its configured GitHub release")
            if type(entry["available"]) is not bool or not isinstance(entry["display_name"], str) or not isinstance(entry["name"], str):
                raise ValueError("Invalid catalog image metadata")
            architecture = entry["architecture"]
            if architecture not in {"x86_64", "arm64"}:
                raise ValueError("Unsupported catalog architecture")
            boot_supported = entry.get("compatibility", {}).get("boot_supported", architecture == "x86_64")
            if type(boot_supported) is not bool:
                raise ValueError("Invalid boot compatibility metadata")
            catalog.append(CatalogImage(
                identifier, entry["name"], entry["display_name"], positive_integer(entry["api"]),
                architecture, entry["available"], safe_name(package["name"]), size,
                checksum(package["sha256"]), positive_integer(package["unpacked_size"]),
                parts, layout, repository, tag, boot_supported,
            ))
        return tuple(catalog)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"Cannot load downloads.json: {error}") from error


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        if urlsplit(new_url).scheme != "https":
            raise ValueError("Refusing an insecure download redirect")
        redirected = super().redirect_request(request, response, code, message, headers, new_url)
        if redirected is not None and urlsplit(request.full_url).netloc != urlsplit(new_url).netloc:
            redirected.remove_header("Authorization")
        return redirected


class ReleaseSource:
    def __init__(self):
        self.token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        self.opener = urllib.request.build_opener(SafeRedirect())
        self.assets: dict[tuple[str, str], list[dict]] = {}

    def request(self, url: str, headers: dict[str, str]):
        request = urllib.request.Request(url, headers={"User-Agent": "HarmonyOS-Emulator-Manager/1.0", **headers})
        try:
            return self.opener.open(request, timeout=30)
        except HTTPError as error:
            code = error.code
            error.close()
            if code in {401, 403, 404}:
                raise OSError(
                    f"GitHub returned HTTP {code}. Private releases require GH_TOKEN or GITHUB_TOKEN "
                    "with Contents: read access to the repository. Check release availability and token permissions."
                ) from None
            raise OSError(f"GitHub download failed: HTTP {code}") from None

    def open(self, image: CatalogImage, part: ImagePart, offset: int = 0):
        headers = {"Accept": "application/octet-stream"}
        url = part.url
        if self.token:
            key = image.repository, image.tag
            auth = {"Authorization": f"Bearer {self.token}", "X-GitHub-Api-Version": "2022-11-28"}
            if key not in self.assets:
                endpoint = f"https://api.github.com/repos/{image.repository}/releases/tags/{quote(image.tag, safe='')}"
                with self.request(endpoint, {**auth, "Accept": "application/vnd.github+json"}) as response:
                    payload = response.read(4 * 1024 * 1024 + 1)
                if len(payload) > 4 * 1024 * 1024:
                    raise ValueError("GitHub release metadata exceeds its size limit")
                metadata = json.loads(payload)
                self.assets[key] = metadata["assets"]
            asset = next((a for a in self.assets[key] if a.get("name") == part.name), None)
            if asset is None or asset.get("size") != part.size or asset.get("browser_download_url") != part.url:
                raise ValueError(f"GitHub asset does not match downloads.json: {part.name}")
            asset_id = positive_integer(asset["id"])
            url = f"https://api.github.com/repos/{image.repository}/releases/assets/{asset_id}"
            headers.update(auth)
        if offset:
            headers["Range"] = f"bytes={offset}-"
        return self.request(url, headers)
