from __future__ import annotations

import base64
import csv
import hashlib
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ecoa.infrastructure.gpu_setup import (
    GpuSetupError,
    WheelInfo,
    _RangeReader,
    _RangeUnsupported,
    _prepare_wheel,
    _extract_members,
    download_cuda,
)


class _RangeResponse(io.BytesIO):
    def __init__(self, data: bytes, start: int, total: int, status: int = 206) -> None:
        end = start + len(data) - 1
        super().__init__(data)
        self.status = status
        self.headers = {
            "Content-Range": f"bytes {start}-{end}/{total}",
            "Content-Length": str(len(data)),
        }
        self.read_called = False

    def read(self, size: int = -1) -> bytes:
        self.read_called = True
        return super().read(size)


def _wheel(
    name: str,
    selected: dict[str, bytes],
    extra: dict[str, bytes] | None = None,
    corrupt_record: bool = False,
) -> bytes:
    files = {**selected, **(extra or {})}
    record_name = f"{name.replace('-', '_')}-1.0.dist-info/RECORD"
    record = io.StringIO()
    writer = csv.writer(record, lineterminator="\n")
    for path, content in files.items():
        recorded_content = content
        if corrupt_record and path in selected:
            recorded_content = bytes((content[0] ^ 1,)) + content[1:]
        digest = base64.urlsafe_b64encode(
            hashlib.sha256(recorded_content).digest()).decode().rstrip("=")
        writer.writerow((path, f"sha256={digest}", len(content)))
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(path, content)
        archive.writestr(record_name, record.getvalue())
    return output.getvalue()


class RangedWheelTests(unittest.TestCase):
    def test_only_required_dlls_are_extracted_and_record_hashes_are_checked(self) -> None:
        required = {
            "nvidia/cublas/bin/cublas64_12.dll": b"cublas",
            "nvidia/cublas/bin/cublasLt64_12.dll": b"cublas-lt",
        }
        content = _wheel(
            "nvidia-cublas-cu12",
            required,
            {"nvidia/cublas/bin/unused.dll": b"unused"},
        )
        wheel = WheelInfo("nvidia-cublas-cu12", "1.0", "https://example.test/cublas.whl",
                          len(content), hashlib.sha256(content).hexdigest())

        def ranged_response(request, timeout: int) -> _RangeResponse:
            header = next(value for key, value in request.header_items() if key.lower() == "range")
            start_text, end_text = header.removeprefix("bytes=").split("-")
            start, end = int(start_text), int(end_text)
            return _RangeResponse(content[start:end + 1], start, len(content))

        with patch("ecoa.infrastructure.gpu_setup.urllib.request.urlopen", side_effect=ranged_response):
            prepared = _prepare_wheel(wheel)
            try:
                with tempfile.TemporaryDirectory() as temp_dir:
                    target = Path(temp_dir)
                    _extract_members(prepared.archive, prepared.members, target)
                    self.assertEqual({p.name for p in target.iterdir()},
                                     {"cublas64_12.dll", "cublasLt64_12.dll"})
                    self.assertEqual((target / "cublas64_12.dll").read_bytes(), b"cublas")
                    self.assertEqual((target / "cublasLt64_12.dll").read_bytes(), b"cublas-lt")
            finally:
                prepared.close()

    def test_selected_dll_hash_mismatch_fails(self) -> None:
        selected = {
            "nvidia/cublas/bin/cublas64_12.dll": b"cublas",
            "nvidia/cublas/bin/cublasLt64_12.dll": b"cublas-lt",
        }
        content = _wheel("nvidia-cublas-cu12", selected, corrupt_record=True)
        wheel = WheelInfo("nvidia-cublas-cu12", "1.0", "https://example.test/cublas.whl",
                          len(content), hashlib.sha256(content).hexdigest())

        def ranged_response(request, timeout: int) -> _RangeResponse:
            header = next(value for key, value in request.header_items() if key.lower() == "range")
            start_text, end_text = header.removeprefix("bytes=").split("-")
            start, end = int(start_text), int(end_text)
            return _RangeResponse(content[start:end + 1], start, len(content))

        with patch("ecoa.infrastructure.gpu_setup.urllib.request.urlopen", side_effect=ranged_response):
            prepared = _prepare_wheel(wheel)
            try:
                with tempfile.TemporaryDirectory() as temp_dir:
                    with self.assertRaises(GpuSetupError):
                        _extract_members(prepared.archive, prepared.members, Path(temp_dir))
                    self.assertFalse((Path(temp_dir) / "cublas64_12.dll").exists())
            finally:
                prepared.close()

    def test_server_ignoring_range_is_rejected_without_reading_full_wheel(self) -> None:
        response = _RangeResponse(b"wheel contents", 0, 100, status=200)
        reader = _RangeReader("https://example.test/cublas.whl", 100)
        with patch("ecoa.infrastructure.gpu_setup.urllib.request.urlopen", return_value=response):
            with self.assertRaises(GpuSetupError):
                reader.read(1)
        self.assertFalse(response.read_called)

    def test_servers_without_range_fall_back_to_verified_full_wheels(self) -> None:
        cublas_files = {
            "nvidia/cublas/bin/cublas64_12.dll": b"cublas",
            "nvidia/cublas/bin/cublasLt64_12.dll": b"cublas-lt",
        }
        cudnn_files = {"nvidia/cudnn/bin/cudnn64_9.dll": b"cudnn"}
        contents = {
            "https://example.test/cublas.whl": _wheel("nvidia-cublas-cu12", cublas_files),
            "https://example.test/cudnn.whl": _wheel("nvidia-cudnn-cu12", cudnn_files),
        }
        names = {
            "https://example.test/cublas.whl": "nvidia-cublas-cu12",
            "https://example.test/cudnn.whl": "nvidia-cudnn-cu12",
        }
        wheels = [
            WheelInfo(names[url], "1.0", url, len(data), hashlib.sha256(data).hexdigest())
            for url, data in contents.items()
        ]

        def download_full(wheel: WheelInfo, destination: Path, on_bytes) -> None:
            data = contents[wheel.url]
            destination.write_bytes(data)
            on_bytes(len(data))

        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "Ecoa" / "cuda"
            with (
                patch("ecoa.infrastructure.gpu_setup.resolve_all", return_value=wheels),
                patch("ecoa.infrastructure.gpu_setup._prepare_wheel",
                      side_effect=_RangeUnsupported("ranges unavailable")),
                patch("ecoa.infrastructure.gpu_setup._download", side_effect=download_full),
                patch("ecoa.infrastructure.gpu_setup.cuda_dir", return_value=target),
            ):
                result = download_cuda()

            self.assertEqual([wheel.selected_size for wheel in result],
                             [len(contents[wheel.url]) for wheel in wheels])
            self.assertEqual(
                {path.name for path in target.iterdir()},
                {".complete", "cublas64_12.dll", "cublasLt64_12.dll", "cudnn64_9.dll"},
            )
            self.assertEqual((target / "cudnn64_9.dll").read_bytes(), b"cudnn")


if __name__ == "__main__":
    unittest.main()
