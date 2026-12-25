import asyncio
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from mimetypes import MimeTypes
from pathlib import Path
from unittest.mock import patch

import yaml

from app.faststart._main import _parse_args, main
from app.faststart._scanner import _is_video, _walk, scan
from app.faststart._scripter import script


def _file(path: str, *, compliant: bool = False) -> dict:
    return {
        "path": path,
        "source": {
            "container": "MPEG-4" if compliant else "Matroska",
            "streamable": compliant,
            "title": None,
            "duration_seconds": None,
            "size_bytes": 0,
            "video": {
                "codec": "AVC" if compliant else "MPEG-4 Visual",
                "width": 1920,
                "height": 1080,
                "fps": 29.97,
                "bitrate_bps": None,
                "bit_depth": 8,
                "chroma_subsampling": "4:2:0",
            },
            "audio": [],
            "subtitles": [],
        },
        "analysis": {
            "compression_priority": "none",
            "estimated_encode_minutes": None,
        },
        "actions": {
            "compress_video": False,
            "drop_title": False,
            "keep_audio": [],
            "keep_subtitles": [],
        },
    }


def _manifest(*files: dict) -> dict:
    return {"root": "/media", "files": list(files)}


def _run_script(data: dict) -> str:
    stdin = io.StringIO(yaml.safe_dump(data))
    stdout = io.StringIO()
    with patch.object(sys, "stdin", stdin), redirect_stdout(stdout):
        asyncio.run(script())
    return stdout.getvalue()


def _run_main(args: list[str], data: dict) -> tuple[int, str, str]:
    stdin = io.StringIO(yaml.safe_dump(data))
    stdout = io.StringIO()
    stderr = io.StringIO()
    with (
        patch.object(sys, "stdin", stdin),
        redirect_stdout(stdout),
        redirect_stderr(stderr),
    ):
        try:
            result = asyncio.run(main(args))
        except SystemExit as error:
            result = int(error.code)
    return result, stdout.getvalue(), stderr.getvalue()


def _run_generated_script(
    data: dict, *, path: Path | None = None
) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    if path is not None:
        env["PATH"] = f"{path}:{env['PATH']}"
    return subprocess.run(
        ["sh"],
        input=_run_script(data),
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )


def _write_fake_ffmpeg(directory: Path) -> Path:
    executable = directory / "ffmpeg"
    executable.write_text(
        "#!/bin/sh\n"
        "for output do :; done\n"
        'printf \'%s\' "${FFMPEG_OUTPUT:-transcoded}" > "$output"\n'
        'test "${FFMPEG_FAIL:-0}" != 1\n'
    )
    executable.chmod(0o755)
    return executable


class TestScript(unittest.TestCase):
    def test_non_mp4_uses_shared_transcode_function(self):
        output = _run_script(_manifest(_file("/media/movie.mkv")))

        self.assertIn("transcode() {\n", output)
        self.assertIn(
            "transcode /media/movie.mkv /media/movie.tmp.mp4 "
            "/media/movie.old.mkv /media/movie.mp4 -i /media/movie.mkv "
            "-map 0:v:0 -c:v libsvtav1 "
            "-crf 32 -preset 6 -movflags +faststart\n",
            output,
        )
        self.assertEqual(output.count("ffmpeg -nostdin"), 1)

    def test_mp4_transcode_does_not_reject_source_as_final_collision(self):
        output = _run_script(_manifest(_file("/media/movie.mp4")))

        self.assertIn(
            "transcode /media/movie.mp4 /media/movie.tmp.mp4 "
            "/media/movie.old.mp4 /media/movie.mp4 ",
            output,
        )

    def test_compliant_video_emits_only_fail_fast_setting(self):
        output = _run_script(_manifest(_file("/media/movie.mp4", compliant=True)))

        self.assertEqual(output, "set -e\n")

    def test_compatible_webm_and_mp4_codecs_pass_through(self):
        for container, video, audio in [
            ("WebM", "VP9", "Opus"),
            ("WebM", "VP9", "Vorbis"),
            ("WebM", "VP8", "Vorbis"),
            ("WebM", "AV1", "Opus"),
            ("MPEG-4", "HEVC", "AAC"),
            ("MPEG-4", "AV1", "AAC"),
        ]:
            with self.subTest(container=container, video=video, audio=audio):
                file = _file("/media/movie", compliant=True)
                file["source"]["container"] = container
                file["source"]["video"]["codec"] = video
                file["source"]["audio"] = [{"index": 0, "codec": audio, "tags": None}]
                file["actions"]["keep_audio"] = [0]
                self.assertEqual(_run_script(_manifest(file)), "set -e\n")
                file["actions"]["drop_title"] = True
                self.assertIn("-metadata title=", _run_script(_manifest(file)))

    def test_webm_video_is_copied_to_webm_with_compatible_audio(self):
        for container, suffix in [("Matroska", "mkv"), ("WebM", "webm")]:
            for codec in ("VP8", "VP9"):
                with self.subTest(container=container, codec=codec):
                    file = _file(f"/media/movie.{suffix}")
                    file["source"]["container"] = container
                    file["source"]["video"]["codec"] = codec
                    file["source"]["audio"] = [
                        {"index": i, "codec": audio, "tags": None}
                        for i, audio in enumerate(("AAC", "Opus", "Vorbis"))
                    ]
                    file["actions"]["keep_audio"] = [0, 1, 2]
                    result, output, error = _run_main(
                        ["script", "--encoder", "nvenc", "--decoder", "cuda"],
                        _manifest(file),
                    )
                    self.assertEqual((result, error), (0, ""))
                    self.assertIn(
                        f"transcode /media/movie.{suffix} /media/movie.tmp.webm "
                        f"/media/movie.old.{suffix} /media/movie.webm "
                        f"-i /media/movie.{suffix} -map 0:v:0 -c:v copy "
                        "-map 0:a:0 -c:a:0 libopus -map 0:a:1 -c:a:1 copy "
                        "-map 0:a:2 -c:a:2 copy\n",
                        output,
                    )
                    self.assertNotIn("-movflags", output)

    def test_av1_container_follows_kept_audio(self):
        for container, codecs, keep, suffix, audio in [
            ("Matroska", ["Opus"], [0], "webm", ["copy"]),
            ("Matroska", ["Opus", "Vorbis"], [0, 1], "webm", ["copy", "copy"]),
            ("Matroska", ["AAC", "Opus"], [1], "webm", ["copy"]),
            ("Matroska", ["AAC", "Opus"], [0, 1], "mp4", ["copy", "aac"]),
            ("Matroska", ["AAC"], [0], "mp4", ["copy"]),
            ("Matroska", [], [], "mp4", []),
            ("WebM", ["AAC"], [0], "mp4", ["copy"]),
            ("WebM", [], [], "mp4", []),
            ("MPEG-4", ["Opus"], [0], "mp4", ["aac"]),
        ]:
            with self.subTest(container=container, codecs=codecs, keep=keep):
                file = _file("/media/movie.mkv")
                file["source"]["container"] = container
                file["source"]["video"]["codec"] = "AV1"
                file["source"]["audio"] = [
                    {"index": i, "codec": codec, "tags": None}
                    for i, codec in enumerate(codecs)
                ]
                file["actions"]["keep_audio"] = keep
                output = _run_script(_manifest(file))
                self.assertIn(f" /media/movie.{suffix} -i ", output)
                self.assertIn("-c:v copy", output)
                for index, codec in enumerate(audio):
                    self.assertIn(f"-c:a:{index} {codec}", output)
                self.assertEqual("-movflags" in output, suffix == "mp4")

    def test_webm_video_is_encoded_to_mp4_for_mp4_source_or_compression(self):
        for container, compress in [("MPEG-4", False), ("Matroska", True)]:
            with self.subTest(container=container):
                file = _file("/media/movie.mkv")
                file["source"]["container"] = container
                file["source"]["video"]["codec"] = "VP9"
                file["actions"]["compress_video"] = compress
                output = _run_script(_manifest(file))
                self.assertIn(" /media/movie.mp4 -i ", output)
                self.assertIn("-c:v libsvtav1", output)

    def test_powershell_quotes_unc_paths_and_uses_selected_encoder(self):
        file = _file(r"\\STACK\download\tmp\movie's [1].mkv")
        result, output, error = _run_main(
            ["script", "--shell", "powershell", "--encoder", "amf", "--decoder", "amf"],
            _manifest(file),
        )
        self.assertEqual((result, error), (0, ""))
        self.assertIn("$ErrorActionPreference = 'Stop'", output)
        self.assertNotIn("lavfi", output)
        self.assertIn(
            r"Invoke-Transcode '\\STACK\download\tmp\movie''s [1].mkv' "
            r"'\\STACK\download\tmp\movie''s [1].tmp.mp4' "
            r"'\\STACK\download\tmp\movie''s [1].old.mkv' "
            r"'\\STACK\download\tmp\movie''s [1].mp4' @(",
            output,
        )
        self.assertIn(
            r"'-i', '\\STACK\download\tmp\movie''s [1].mkv', "
            "'-map', '0:v:0', '-c:v', 'av1_amf'",
            output,
        )
        self.assertIn(
            "'d3d11va=faststart:0', '-init_hw_device', 'amf=amf@faststart', "
            "'-hwaccel', 'amf', '-hwaccel_device', 'amf', "
            "'-hwaccel_output_format', 'amf'",
            output,
        )
        self.assertIn("'-pix_fmt', '+amf'", output)
        self.assertNotIn("'-vf'", output)

    def test_powershell_rejects_unmapped_posix_paths(self):
        result, output, error = _run_main(
            ["script", "--shell", "powershell"],
            _manifest(_file("/mnt/download/movie.mkv")),
        )
        self.assertEqual((result, output), (1, ""))
        self.assertIn("PowerShell requires a Windows drive or UNC path", error)

    def test_compression_requires_action_even_for_high_priority(self):
        file = _file("/media/movie.mp4", compliant=True)
        file["analysis"]["compression_priority"] = "high"
        self.assertEqual(_run_script(_manifest(file)), "set -e\n")

        file["actions"]["compress_video"] = True
        file["analysis"]["compression_priority"] = "none"
        self.assertIn(
            "-c:v libsvtav1 -crf 32 -preset 6",
            _run_script(_manifest(file)),
        )

    def test_existing_av1_is_copied_for_remux(self):
        file = _file("/media/movie.mkv")
        file["source"]["video"]["codec"] = "AV1"
        result, output, _ = _run_main(["script", "--encoder", "nvenc"], _manifest(file))
        self.assertEqual(result, 0)
        self.assertIn("-map 0:v:0 -c:v copy", output)
        self.assertNotIn("av1_nvenc", output)

    def test_hardware_encoder_is_used_for_actual_encode(self):
        for choice, encoder in [("amf", "av1_amf"), ("nvenc", "av1_nvenc")]:
            with self.subTest(choice=choice):
                result, output, _ = _run_main(
                    ["script", "--encoder", choice],
                    _manifest(_file("/media/movie.mkv")),
                )
                self.assertEqual(result, 0)
                self.assertNotIn("lavfi", output)
                self.assertIn(f"-map 0:v:0 -c:v {encoder}", output)

    def test_cuda_and_nvenc_use_the_same_device_and_skip_decoder_for_remux(self):
        remux = _file("/media/remux.mkv")
        remux["source"]["video"]["codec"] = "AV1"
        result, output, error = _run_main(
            ["script", "--encoder", "nvenc", "--decoder", "cuda", "--device", "2"],
            _manifest(_file("/media/movie.mkv"), remux),
        )
        self.assertEqual((result, error), (0, ""))
        self.assertIn(
            "-init_hw_device cuda=faststart:2 -hwaccel cuda -hwaccel_device faststart "
            "-hwaccel_output_format cuda -i /media/movie.mkv -map 0:v:0 -c:v av1_nvenc",
            output,
        )
        self.assertIn("-i /media/remux.mkv -map 0:v:0 -c:v copy", output)
        self.assertEqual(output.count("-hwaccel_device"), 1)

    def test_amf_encoder_rejects_d3d11_decoder(self):
        result, output, error = _run_main(
            [
                "script",
                "--shell",
                "powershell",
                "--encoder",
                "amf",
                "--decoder",
                "d3d11va",
                "--device",
                "1",
            ],
            _manifest(_file(r"C:\media\movie.mkv")),
        )
        self.assertEqual((result, output), (1, ""))
        self.assertIn("For AMF, use amf or cpu", error)

    def test_amf_selects_input_format_and_fallback_per_file(self):
        files = [_file(f"/media/{name}.mkv") for name in ("eight", "ten", "422")]
        files[1]["source"]["video"]["bit_depth"] = 10
        files[2]["source"]["video"]["chroma_subsampling"] = "4:2:2"
        result, output, error = _run_main(
            ["script", "--encoder", "amf"], _manifest(*files)
        )

        self.assertEqual((result, error), (0, ""))
        eight, ten, chroma422 = [
            line for line in output.splitlines() if line.startswith("transcode ")
        ]
        self.assertIn("-c:v av1_amf", eight)
        self.assertIn("-vf format=nv12", eight)
        self.assertNotIn("-hwaccel", eight)
        self.assertIn("-c:v libsvtav1 -crf 32 -preset 6 -pix_fmt yuv420p10le", ten)
        self.assertIn("-c:v libaom-av1", chroma422)
        self.assertTrue(chroma422.endswith("-pix_fmt + -movflags +faststart"))

    def test_amf_software_fallback_ignores_requested_gpu_decoder_and_device(self):
        file = _file(r"C:\media\movie.mkv")
        file["source"]["video"]["bit_depth"] = 10
        result, output, error = _run_main(
            [
                "script",
                "--shell",
                "powershell",
                "--encoder",
                "amf",
                "--decoder",
                "amf",
                "--device",
                "0",
            ],
            _manifest(file),
        )
        self.assertEqual((result, error), (0, ""))
        self.assertIn("'libsvtav1'", output)
        self.assertIn("'yuv420p10le'", output)
        self.assertNotIn("-hwaccel", output)
        self.assertNotIn("format=nv12", output)

    def test_hardware_decode_for_software_encode_uses_system_memory(self):
        result, output, error = _run_main(
            ["script", "--decoder", "vaapi", "--device", "/dev/dri/renderD129"],
            _manifest(_file("/media/movie.mkv")),
        )
        self.assertEqual((result, error), (0, ""))
        self.assertIn(
            "-hwaccel vaapi -hwaccel_device /dev/dri/renderD129 -i /media/movie.mkv",
            output,
        )
        self.assertNotIn("-hwaccel_output_format", output)

    def test_selected_audio_uses_per_output_codec(self):
        file = _file("/media/movie.mp4", compliant=True)
        file["source"]["audio"] = [
            {"index": 0, "codec": "AAC", "tags": None},
            {"index": 1, "codec": "Opus", "tags": None},
            {"index": 2, "codec": "AAC", "tags": None},
        ]
        file["actions"]["keep_audio"] = [1, 2]
        output = _run_script(_manifest(file))
        self.assertIn("-c:v copy -map 0:a:1 -c:a:0 aac -map 0:a:2 -c:a:1 copy", output)

    def test_generated_commands_quote_paths(self):
        output = _run_script(_manifest(_file("/media/my movie.mkv")))

        self.assertIn(
            "transcode '/media/my movie.mkv' '/media/my movie.tmp.mp4' "
            "'/media/my movie.old.mkv' '/media/my movie.mp4' ",
            output,
        )

    def test_rerun_skips_completed_non_mp4(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "movie.mkv"
            backup = Path(directory) / "movie.old.mkv"
            final = Path(directory) / "movie.mp4"
            backup.touch()
            final.touch()

            result = _run_generated_script(_manifest(_file(str(source))))

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(backup.exists())
            self.assertTrue(final.exists())

    def test_rerun_finishes_interrupted_promotion(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "movie.mkv"
            temporary = Path(directory) / "movie.tmp.mp4"
            backup = Path(directory) / "movie.old.mkv"
            final = Path(directory) / "movie.mp4"
            temporary.write_text("transcoded")
            backup.touch()

            result = _run_generated_script(_manifest(_file(str(source))))

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(temporary.exists())
            self.assertEqual(final.read_text(), "transcoded")

    def test_failed_ffmpeg_output_is_retranscoded_on_rerun(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "movie.mkv"
            temporary = root / "movie.tmp.mp4"
            backup = root / "movie.old.mkv"
            final = root / "movie.mp4"
            source.touch()
            _write_fake_ffmpeg(root)
            data = _manifest(_file(str(source)))

            with patch.dict(
                os.environ, {"FFMPEG_FAIL": "1", "FFMPEG_OUTPUT": "broken"}
            ):
                failed = _run_generated_script(data, path=root)

            self.assertNotEqual(failed.returncode, 0)
            self.assertTrue(source.exists())
            self.assertTrue(temporary.exists())
            self.assertEqual(temporary.read_text(), "broken")

            with patch.dict(os.environ, {"FFMPEG_FAIL": "0", "FFMPEG_OUTPUT": "valid"}):
                resumed = _run_generated_script(data, path=root)

            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            self.assertFalse(temporary.exists())
            self.assertTrue(backup.exists())
            self.assertEqual(final.read_text(), "valid")

    def test_rerun_rejects_inconsistent_non_mp4_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "movie.mkv"
            backup = root / "movie.old.mkv"
            final = root / "movie.mp4"
            source.touch()
            backup.touch()
            final.touch()

            result = _run_generated_script(_manifest(_file(str(source))))

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("inconsistent transcode state", result.stderr)


class TestScan(unittest.TestCase):
    def test_windows_uses_builtin_mime_lookup_without_python_magic(self):
        with (
            patch("app._mime.sys.platform", "win32"),
            patch("app._mime.mimetypes.guess_file_type", MimeTypes().guess_file_type),
            patch.dict(sys.modules, {"magic": None}),
        ):
            self.assertTrue(_is_video(Path("movie.mp4")))
            self.assertTrue(_is_video(Path("movie.MKV")))
            self.assertFalse(_is_video(Path("notes.txt")))
            self.assertFalse(_is_video(Path("unknown.extension")))

    def test_scan_drops_non_null_titles_by_default(self):
        cases = [(None, False), ("Movie Title", True), ("", True)]

        for title, expected in cases:
            with self.subTest(title=title):
                path = Path("/media/movie.mkv")
                source = _file(str(path))["source"]
                source["title"] = title
                stdout = io.StringIO()

                with (
                    patch("app.faststart._scanner._walk", return_value=iter([path])),
                    patch("app.faststart._scanner._transform", return_value=source),
                    redirect_stdout(stdout),
                ):
                    asyncio.run(scan(Path("/media")))

                data = yaml.safe_load(stdout.getvalue())
                self.assertEqual(data["files"][0]["actions"]["drop_title"], expected)

    def test_scan_defaults_to_compression_only_for_high_priority(self):
        path = Path("/media/movie.mp4")
        source = _file(str(path), compliant=True)["source"]
        source["duration_seconds"] = 3600
        for bitrate, priority in [
            (None, "manual"),
            (3_499_999, "none"),
            (3_500_000, "review"),
            (5_999_999, "review"),
            (6_000_000, "high"),
        ]:
            with self.subTest(bitrate=bitrate):
                source["video"]["bitrate_bps"] = bitrate
                stdout = io.StringIO()
                with (
                    patch("app.faststart._scanner._walk", return_value=iter([path])),
                    patch("app.faststart._scanner._transform", return_value=source),
                    redirect_stdout(stdout),
                ):
                    asyncio.run(scan(Path("/media")))

                file = yaml.safe_load(stdout.getvalue())["files"][0]
                self.assertEqual(file["source"]["video"]["bitrate_bps"], bitrate)
                self.assertEqual(file["analysis"]["compression_priority"], priority)
                self.assertEqual(file["analysis"]["estimated_encode_minutes"], 52)
                self.assertEqual(file["actions"]["compress_video"], priority == "high")

    def test_scan_limits_bitrate_review_to_mp4_avc(self):
        path = Path("/media/movie.webm")
        for container, codec in [
            ("WebM", "VP9"),
            ("MPEG-4", "HEVC"),
            ("MPEG-4", "AV1"),
            ("Matroska", "AVC"),
        ]:
            with self.subTest(container=container, codec=codec):
                source = _file(str(path), compliant=True)["source"]
                source["container"] = container
                source["title"] = "Movie title"
                source["video"].update(codec=codec, bitrate_bps=8_000_000)
                stdout = io.StringIO()
                with (
                    patch("app.faststart._scanner._walk", return_value=iter([path])),
                    patch("app.faststart._scanner._transform", return_value=source),
                    redirect_stdout(stdout),
                ):
                    asyncio.run(scan(Path("/media")))

                file = yaml.safe_load(stdout.getvalue())["files"][0]
                self.assertEqual(file["analysis"]["compression_priority"], "none")
                self.assertFalse(file["actions"]["compress_video"])
                self.assertEqual(file["actions"]["drop_title"], container != "WebM")

    def test_walk_ignores_generated_backup_and_temporary_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "movie.mkv"
            backup = root / "movie.old.mkv"
            video.touch()
            backup.touch()
            (root / "movie.tmp.mp4").touch()
            (root / "movie.tmp.webm").touch()

            with patch(
                "app.faststart._scanner._is_video", return_value=True
            ) as is_video:
                files = list(_walk(root))

            self.assertEqual(files, [video])
            is_video.assert_called_once_with(video)


class TestCleanup(unittest.TestCase):
    def test_cleanup_removes_backup_when_final_mp4_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "movie.mkv"
            backup = Path(directory) / "movie.old.mkv"
            final = Path(directory) / "movie.mp4"
            backup.touch()
            final.touch()

            result, stdout, stderr = _run_main(
                ["cleanup"], _manifest(_file(str(source)))
            )

            self.assertEqual(result, 0)
            self.assertFalse(backup.exists())
            self.assertEqual(stdout, f"removed {backup}\n")
            self.assertEqual(stderr, "")

    def test_cleanup_and_revert_use_webm_output(self):
        for command in ("cleanup", "revert"):
            with (
                self.subTest(command=command),
                tempfile.TemporaryDirectory() as directory,
            ):
                source = Path(directory) / "movie.mkv"
                backup = Path(directory) / "movie.old.mkv"
                final = Path(directory) / "movie.webm"
                backup.touch()
                final.touch()
                file = _file(str(source))
                file["source"]["video"]["codec"] = "VP9"

                result, _, stderr = _run_main([command], _manifest(file))

                self.assertEqual((result, stderr), (0, ""))
                self.assertEqual(
                    list(Path(directory).iterdir()),
                    [final if command == "cleanup" else source],
                )

    def test_cleanup_includes_compression_only_action(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "movie.mp4"
            backup = Path(directory) / "movie.old.mp4"
            source.touch()
            backup.touch()
            file = _file(str(source), compliant=True)
            file["actions"]["compress_video"] = True

            result, stdout, stderr = _run_main(["cleanup"], _manifest(file))

            self.assertEqual((result, stdout, stderr), (0, f"removed {backup}\n", ""))
            self.assertFalse(backup.exists())

    def test_cleanup_skips_missing_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "movie.mkv"
            final = Path(directory) / "movie.mp4"
            final.touch()

            result, stdout, stderr = _run_main(
                ["cleanup"], _manifest(_file(str(source)))
            )

            self.assertEqual((result, stdout, stderr), (0, "", ""))

    def test_cleanup_preserves_backup_when_final_mp4_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "movie.mkv"
            backup = Path(directory) / "movie.old.mkv"
            backup.touch()

            result, stdout, stderr = _run_main(
                ["cleanup"], _manifest(_file(str(source)))
            )

            self.assertEqual(result, 1)
            self.assertTrue(backup.exists())
            self.assertEqual(stdout, "")
            self.assertIn(f"final file not found: {source.with_suffix('.mp4')}", stderr)

    def test_cleanup_ignores_manifest_entries_that_needed_no_processing(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "movie.mp4"
            backup = Path(directory) / "movie.old.mp4"
            source.touch()
            backup.touch()

            result, stdout, stderr = _run_main(
                ["cleanup"], _manifest(_file(str(source), compliant=True))
            )

            self.assertEqual((result, stdout, stderr), (0, "", ""))
            self.assertTrue(backup.exists())


class TestRevert(unittest.TestCase):
    def test_revert_restores_original_after_completed_or_interrupted_transcode(self):
        for suffix in (".mp4", ".mkv"):
            for output_name in ("movie.mp4", "movie.tmp.mp4", None):
                with (
                    self.subTest(suffix=suffix, output_name=output_name),
                    tempfile.TemporaryDirectory() as directory,
                ):
                    root = Path(directory)
                    source = root / f"movie{suffix}"
                    backup = root / f"movie.old{suffix}"
                    backup.write_text("original")
                    if output_name is not None:
                        (root / output_name).write_text("transcoded")
                    data = _manifest(_file(str(source)))

                    self.assertEqual(
                        _run_main(["revert"], data), (0, f"restored {source}\n", "")
                    )
                    self.assertEqual(source.read_text(), "original")
                    self.assertEqual(list(root.iterdir()), [source])
                    self.assertEqual(_run_main(["revert"], data), (0, "", ""))

    def test_revert_preserves_files_when_non_mp4_source_already_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "movie.mkv"
            backup = root / "movie.old.mkv"
            final = root / "movie.mp4"
            source.write_text("existing")
            backup.write_text("original")
            final.write_text("transcoded")

            result, stdout, stderr = _run_main(
                ["revert"], _manifest(_file(str(source)))
            )

            self.assertEqual((result, stdout), (1, ""))
            self.assertIn(f"source already exists: {source}", stderr)
            self.assertEqual(source.read_text(), "existing")
            self.assertEqual(backup.read_text(), "original")
            self.assertEqual(final.read_text(), "transcoded")


class TestArguments(unittest.TestCase):
    def test_script_no_longer_accepts_output_directory(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            _parse_args(["script", "--output", "/output"])
