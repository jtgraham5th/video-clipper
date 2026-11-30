from pathlib import Path

from pipeline.transcript import caption_command, excerpt, transcript_from_vtt

VTT = """WEBVTT
Kind: captions
Language: en

00:00:01.000 --> 00:00:04.000 align:start position:0%
Hello,<00:00:01.200><c> hello</c>

00:00:04.000 --> 00:00:08.000 align:start position:0%
&gt;&gt; Hello, hello everyone.

00:00:08.000 --> 00:00:12.000 align:start position:0%
&gt;&gt; Hello, hello everyone.

00:00:12.500 --> 00:00:20.000 align:start position:0%
Welcome to the show.
"""


def test_caption_download_requests_uploaded_and_automatic_english():
    from slice_manifest import js_runtime_args

    extra = js_runtime_args()
    command = caption_command("https://www.youtube.com/watch?v=abc", Path("."), ["yt-dlp"], extra)
    assert "--write-subs" in command
    assert "--write-auto-subs" in command
    assert command[command.index("--sub-langs") + 1] == "en-orig,en"
    assert command[command.index("--extractor-args") + 1] == "youtube:skip=translated_subs"
    assert command[command.index("--remote-components") + 1] == "ejs:github"
    assert command.index("--no-simulate") > command.index("--print")


def test_transcript_keeps_times_and_drops_rolling_duplicates():
    text = transcript_from_vtt(VTT)
    assert text == (
        "[00:00:01] Hello, hello\n"
        "[00:00:04] >> Hello, hello everyone.\n"
        "[00:00:12] Welcome to the show.\n"
    )


def test_excerpt_gives_the_boundary_line_to_the_next_batch():
    rows = [(1, "open"), (4, "middle"), (12, "close")]
    first = excerpt(rows, "00:00:00", "00:00:04", last=False)
    second = excerpt(rows, "00:00:04", "00:00:12", last=True)
    assert first == "[00:00:01] open"
    assert "[00:00:04]" in second
    assert "[00:00:12]" in second
