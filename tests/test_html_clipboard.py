"""Formatting survives a correction: the HTML patcher, and the clipboard with two formats."""

from __future__ import annotations

import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from proofread import desktop_cli
from proofread.desktop import clipboard as clipboard_module
from proofread.desktop.clipboard import Snapshot, WlClipboard, Xclip, Xsel
from proofread.diff_guard import Hunk, ProofreadPlan, apply_hunks
from proofread.html_preserve import MAX_HTML_CHARS, corrected_html, hunks_between, patch_html_with_hunks, with_list_markers
from proofread.review import Checked
from tests import test_desktop
from tests.fake_desktop import TEXT_TYPES, FakeDesktop, text_entry


def hunk(plain: str, old: str, new: str, *, enabled: bool = True) -> Hunk:
    start = plain.index(old)
    return Hunk(1, start, start + len(old), old, new, "typo", enabled)


class PatchTests(unittest.TestCase):
    def assert_patched(self, source: str, plain: str, corrected: str, expected: str | None) -> None:
        self.assertEqual(corrected_html(source, plain, corrected), expected)

    def test_tags_attributes_and_links_stay(self) -> None:
        self.assert_patched(
            '<p style="color:red">hallo <b>wlet</b>, <a href="https://x.de/?a=1&amp;b=wlet">hire</a> <i>klicken</i></p>',
            "hallo wlet, hire klicken",
            "Hallo Welt, hier klicken",
            '<p style="color:red">Hallo <b>Welt</b>, <a href="https://x.de/?a=1&amp;b=wlet">hier</a> <i>klicken</i></p>',
        )

    def test_a_word_that_is_only_partly_formatted(self) -> None:
        self.assert_patched("<b>h</b>allo", "hallo", "Hallo", "<b>H</b>allo")
        self.assert_patched("<b>Ha</b>lo du", "Halo du", "Hallo du", "<b>Ha</b>llo du")

    def test_lists_with_and_without_markers_in_the_text(self) -> None:
        source = "<ul>\n  <li>eins</li>\n  <li><b>zwo</b> drei</li>\n</ul>"
        expected = "<ul>\n  <li>Eins</li>\n  <li><b>zwei</b> drei</li>\n</ul>"
        for one, two in (("", ""), ("* ", "* "), ("  • ", "  • "), ("1. ", "2. ")):
            with self.subTest(one):
                self.assert_patched(
                    source, f"{one}eins\n{two}zwo drei\n", f"{one}Eins\n{two}zwei drei\n", expected
                )
        self.assert_patched(source, "* eins\n* zwo drei", "- eins\n* zwo drei", None)  # the marker isn't in the HTML

    def test_a_number_that_looks_like_the_marker(self) -> None:
        self.assert_patched("<ol><li>1 ei</li></ol>", "1. 1 ei", "1. 1 Ei", "<ol><li>1 Ei</li></ol>")
        self.assert_patched("<ul><li>- ei</li></ul>", "- ei", "- Ei", "<ul><li>- Ei</li></ul>")

    def test_outlook(self) -> None:
        source = (
            '<html xmlns:o="urn:schemas-microsoft-com:office:office"><head><title>x</title>'
            "<style><!-- p.MsoNormal {margin:0} --></style><!--[if gte mso 9]><xml><o:x>1</o:x></xml><![endif]-->"
            "</head><body lang=DE><!--StartFragment-->\r\n<p class=MsoNormal><span class=SpellE>halo</span> Herr\r\n"
            "M&uuml;ller,<o:p></o:p></p><p class=MsoNormal><o:p>&nbsp;</o:p></p>"
            "<p class=MsoListParagraph><![if !supportLists]><span>·<span>&nbsp;&nbsp; </span></span><![endif]>"
            "das is gut<o:p></o:p></p><!--EndFragment--></body></html>"
        )
        plain = "halo Herr Müller,\r\n\r\n·   das is gut\r\n"
        patched = corrected_html(source, plain, "Hallo Herr Müller,\r\n\r\n·   Das ist gut\r\n")
        self.assertEqual(
            patched,
            source.replace(">halo<", ">Hallo<").replace("das is gut", "Das ist gut"),
        )

    def test_only_the_fragment_counts(self) -> None:
        source = "<body>davor<!-- StartFragment --><b>eins</b><!-- EndFragment -->danach</body>"
        self.assert_patched(source, "eins", "Eins", source.replace("eins", "Eins"))

    def test_entities_are_read_and_written(self) -> None:
        self.assert_patched("a &lt; b &amp; ce", "a < b & ce", "a < b & c", "a &lt; b &amp; c")
        self.assert_patched("<p>A und B</p>", "A und B", "A & <B>", "<p>A &amp; &lt;B&gt;</p>")
        self.assert_patched("a&nbsp;&#8211;&#xA0;bb", "a – bb", "a, bb", "a,&#xA0;bb")
        self.assert_patched("a &amp b ce", "a & b ce", "a & b c", "a &amp b c")
        self.assert_patched("x &NotEqualTilde; y", "x \u2242\u0338 y", "x \u2242 y", None)  # half an entity

    def test_the_result_is_never_read_as_a_tag_or_entity(self) -> None:
        self.assert_patched("<p>a & c</p>", "a & c", "a &lt; c", None)
        self.assert_patched("<p>a c</p>", "a c", "a &lt; c", "<p>a &amp;lt; c</p>")
        self.assert_patched("<p>ab</p>", "ab", "a<script>b", "<p>a&lt;script&gt;b</p>")

    def test_whitespace_is_only_changed_where_it_is_the_same(self) -> None:
        self.assert_patched("<p>a\n    b ?</p>", "a b ?", "a b?", "<p>a\n    b?</p>")
        self.assert_patched("a&nbsp; b", "a  b", "a b", "a&nbsp;b")
        self.assert_patched("<b>a </b> b", "a b", "ab", None)  # the other space would stay
        self.assert_patched("<pre>a  b\nce</pre>", "a  b\nce", "a b\nc", "<pre>a b\nc</pre>")

    def test_where_new_text_goes(self) -> None:
        for source, plain, corrected, expected in (
            ("<b>Hallo</b> Welt", "Hallo Welt", "Hallo, Welt", "<b>Hallo</b>, Welt"),
            ("<b>hallo</b> , du", "hallo , du", "Hallo, du", "<b>Hallo</b>, du"),
            ("<b>Hund</b> da", "Hund da", "Hunde da", "<b>Hunde</b> da"),
            ("<p><a href=x>Link</a></p><p>b</p>", "Link\nb", "Link.\nb", "<p><a href=x>Link.</a></p><p>b</p>"),
            ("<p>a</p><p><i>elt</i></p>", "a\nelt", "a\nWelt", "<p>a</p><p><i>Welt</i></p>"),
            ("a <i>c</i>", "a c", "a b c", "a b <i>c</i>"),
        ):
            with self.subTest(source):
                self.assert_patched(source, plain, corrected, expected)

    def test_changes_across_tags_are_refused(self) -> None:
        self.assert_patched("<b>in</b> <i>dem</i>", "in dem", "im", None)
        self.assert_patched("<p>a</p><p>b</p>", "a\nb", "a b", None)
        self.assert_patched("<p>Eins. Zwei.</p>", "Eins. Zwei.", "Eins.\n\nZwei.", None)
        plain = "eins zwei"
        self.assertIsNone(patch_html_with_hunks("<b>eins</b> zwei", plain, [hunk(plain, "eins zwei", "x")]))

    def test_other_text_is_refused(self) -> None:
        for source, plain in (
            ("<p>foo</p>", "bar"), ("<p>foo bar</p>", "foo"), ("foo", "foo bar"),
            ("<p>foo bar</p>", "foobar"), ("foo<b>bar</b>", "foo bar"),
            ("foo<span style='display:none'>x</span>", "foo"), ("", "foo"), ("<p></p>", " "),
            ("Version:0.9\r\nfoo", "Version:0.9 foo"), ("x" * (MAX_HTML_CHARS + 1), "x"),
        ):
            with self.subTest(source[:40]):
                self.assertIsNone(patch_html_with_hunks(source, plain, []))

    def test_broken_html_is_no_crash(self) -> None:
        for source in ("<b>foo", "foo</b></p>", "foo<!-- x", "foo<", "<![foo", "<!DOCTYPE", "&#xFFFFFFFF;foo", "<p foo"):
            with self.subTest(source):
                self.assertIn(patch_html_with_hunks(source, "foo", []), (source, None))

    def test_only_enabled_hunks_that_fit(self) -> None:
        plain = "eins zwei"
        patch = lambda *hunks: patch_html_with_hunks("<b>eins</b> zwei", plain, hunks)  # noqa: E731
        off = hunk(plain, "zwei", "drei", enabled=False)
        self.assertEqual(patch(hunk(plain, "eins", "Eins"), off), "<b>Eins</b> zwei")
        self.assertEqual(patch(off), "<b>eins</b> zwei")
        self.assertIsNone(patch(Hunk(1, 0, 4, "zwei", "x", "typo", True)))
        overlapping = [hunk(plain, "eins", "Eins"), hunk(plain, "ins", "x")]
        self.assertEqual(patch(*overlapping), f"<b>{apply_hunks(plain, overlapping)[:4]}</b> zwei")

    def test_the_difference_leads_to_the_corrected_text(self) -> None:
        long = "das ist ein satz mit wörtern und , komma. " * 60
        for old, new in (("", ""), ("", "a"), ("a", ""), ("a b c", "a x c d"), (long, long.replace("satz", "Satz").replace(" ,", ","))):
            hunks = hunks_between(old, new)
            self.assertEqual(apply_hunks(old, hunks), new)
        words = " ".join(f"wort{i} und der satz ." for i in range(150))
        hunks = hunks_between(words, words.replace("satz .", "Satz."))
        self.assertEqual(len(hunks), 300)

    def test_a_rewritten_text_takes_no_time(self) -> None:
        started = time.monotonic()
        self.assertIsNone(corrected_html("<b>das</b> ist es. " * 200, "das ist es. " * 200, "ganz anders " * 300))
        self.assertLess(time.monotonic() - started, 2)


# ----- the clipboard, on a stand-in for the desktop -----


def press(state: FakeDesktop, shortcut: str) -> None:
    """An app that copies and pastes with formatting."""
    pasting = shortcut.lower() == "ctrl+v"
    test_desktop.press(state, shortcut)
    if pasting:
        state.pasted = state.clipboard
    elif shortcut.lower() in ("ctrl+c", "ctrl+shift+c") and not state.deaf and state.selection and state.formatted:
        state.clipboard = html_entry(state.selection, state.formatted)


def html_entry(text: str, html: str) -> dict:
    return {"types": [*TEXT_TYPES, "text/html"], "data": text, "html": html}


def clipboard_tool(state: FakeDesktop, name: str, args: list[str], data: bytes) -> None:
    where = "primary" if "primary" in args or "--primary" in args else "clipboard"
    entry = vars(state)[where]
    if name != "wl-copy" and "-i" not in args and "text/html" in args and entry and "html" in entry:
        sys.stdout.buffer.write(entry["html"].encode())
    else:
        test_desktop.clipboard_tool(state, name, args, data)


def run_tool(state: FakeDesktop, argv: list[str], **options: object) -> object:
    """Also plays the process of set_html()."""
    if argv[0] != sys.executable:
        return state.run(argv, **options)
    state.calls.append(f"owner {argv[-1]}")
    if not state.owner_works:
        return subprocess.CompletedProcess(argv, 1)
    data = options["input"]
    size = struct.unpack_from("=I", data)[0] + 4
    state.clipboard = html_entry(data[size:].decode(), data[4:size].decode())
    return subprocess.CompletedProcess(argv, 0)


class ListMarkerTests(unittest.TestCase):
    """The plain text is what Firefox 162 copies: a list only keeps its indentation there."""

    def assert_marked(self, source: str, plain: str, expected: str) -> None:
        with self.subTest(source):
            self.assertEqual(with_list_markers(source, plain), expected)

    def test_markers_come_from_the_html(self) -> None:
        for source, plain, expected in (
            ("<div>hi,</div><ul><li>a</li><li>b</li></ul>", "hi,\n\n    a\n    b", "hi,\n\n    - a\n    - b"),
            ("<ul style='list-style-type: \"- \";'><li>a</li></ul>", "    a", "    - a"),
            ("<ol start=3><li>a</li><li>1 b</li></ol>", "    a\n    1 b", "    3. a\n    4. 1 b"),
            ("<ol><li>a</li><li value=7>b</li><li>c</li></ol>", "    a\n    b\n    c", "    1. a\n    7. b\n    8. c"),
            (
                "<ul><li>a<ol><li>b</li></ol></li><li>c<br>d</li></ul>",
                "    a\n        b\n    c\n    d",
                "    - a\n        1. b\n    - c\n    d",
            ),
            ("<ul><li>a</li><li><br></li></ul><p>b</p>", "    a\n\nb", "    - a\n\nb"),
            ("<ul><li>a</li><li>b</li></ul>", "    a\r\n    b", "    - a\r\n    - b"),
        ):
            self.assert_marked(source, plain, expected)

    def test_the_first_item_may_be_the_rest_of_one(self) -> None:
        self.assert_marked("<li>kaufen</li><li>eier</li>", "kaufen\neier", "kaufen\n- eier")

    def test_nothing_is_added_twice_or_where_there_was_none(self) -> None:
        for source, plain in (
            ("<ul><li>a</li><li>b</li></ul>", "  * a\n  * b"),
            ("<ol><li>a</li></ol>", " 1. a"),
            ("<ul><li>- a</li></ul>", "    - a"),
            ("<ul style='list-style: none'><li>a</li></ul>", "    a"),
            ("<ul><li style='list-style-type:none'>a</li></ul>", "    a"),
            ("<div>- a</div>", "- a"),
            ("<ul><li>a</li></ul>", "was anderes"),
            ("", "a"),
        ):
            self.assert_marked(source, plain, plain)


class HtmlDesktopTests(test_desktop.DesktopTestCase):
    HTML = "<b>hallo</b> welt"
    PATCHED = "<b>Hallo</b>, Welt."
    TERMINAL = [{**test_desktop.EDITOR, "app": "foot"}]
    run_tool = staticmethod(run_tool)

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(mock.patch.object(test_desktop.fake_desktop, "press", press))
        self.enterContext(mock.patch.object(test_desktop.fake_desktop, "clipboard_tool", clipboard_tool))

    def fake(self, kind: str, *tools: str, **state: object) -> FakeDesktop:
        state = {"formatted": self.HTML, "owner_works": True, "pasted": None, "selection": "hallo welt", **state}
        return super().fake(kind, *tools, **state)

    def owners(self, fake: FakeDesktop) -> list[str]:
        return [call for call in fake.calls if call.startswith("owner")]

    def test_the_formatting_is_pasted(self) -> None:
        for kind in test_desktop.TOOLS:
            with self.subTest(kind):
                fake = self.fake(kind)
                self.assertEqual(self.check()[0], 0)
                self.assertEqual((fake.content, fake.pasted["html"]), (test_desktop.NEW, self.PATCHED))
                self.assertEqual(self.owners(fake), ["owner x11" if kind == "x11" else "owner wayland"])
                self.assertEqual(fake.clipboard, text_entry("alt"))

    def test_also_without_a_popup(self) -> None:
        fake = self.fake("niri")
        plan = ProofreadPlan("hallo welt", "Hallo welt", [Hunk(1, 0, 5, "hallo", "Hallo", "case", True)])
        with mock.patch.object(desktop_cli, "check_loader", return_value=lambda *_args: Checked(plan, "")):
            self.assertEqual(self.check("--mode", "quick")[0], 0)
        self.assertEqual((fake.content, fake.pasted["html"]), ("Hallo welt", "<b>Hallo</b> welt"))

    def test_plain_text_where_html_isnt_safe_or_possible(self) -> None:
        for state in ({"formatted": "<b>was anderes</b>"}, {"formatted": ""}, {"owner_works": False}):
            with self.subTest(state):
                fake = self.fake("sway", **state)
                self.assertEqual(self.check()[0], 0)
                self.assertEqual(fake.content, test_desktop.NEW)
                self.assertNotIn("text/html", fake.pasted["types"])
                self.assertEqual(fake.clipboard, text_entry("alt"))

    def test_a_list_keeps_its_markers_in_plain_text(self) -> None:
        source = "<div>Eins. Zwei:</div><ul><li>milch</li><li>eier</li></ul>"
        fixed = "Eins. Zwei:\n\n    - Milch\n    - Eier"
        copied = "Eins. Zwei:\n\n    milch\n    eier"
        # A paragraph break can't be put into the HTML, so the app gets plain text.
        for answer, html in ((fixed, True), (fixed.replace(". ", ".\n\n"), False)):
            for kept_focus in (True, False):  # False: the text is copied once more, and compared
                with self.subTest(html=html, kept_focus=kept_focus):
                    fake = self.fake("niri", formatted=source, selection=copied, content=copied)
                    code, popup = self.check("--mode", "both", answer=answer, kept_focus=kept_focus)
                    self.assertEqual(code, 0)
                    self.assertEqual(popup.call_args[0][0], "Eins. Zwei:\n\n    - milch\n    - eier")
                    self.assertEqual((fake.content, "html" in fake.pasted), (answer, html))
                    if html:
                        expected = source.replace("milch", "Milch").replace("eier", "Eier")
                        self.assertEqual(fake.pasted["html"], expected)

    def test_a_terminal_only_gets_plain_text(self) -> None:
        fake = self.fake("sway", windows=self.TERMINAL)
        self.check()
        self.assertEqual(fake.clipboard, text_entry(test_desktop.NEW))
        self.assertFalse(self.owners(fake) or [call for call in fake.calls if "--type text/html" in call])

    def test_what_is_only_copied_keeps_the_formatting(self) -> None:
        entry = html_entry("hallo welt", self.HTML)
        for args, state, config in (
            (["--mode", "clipboard"], {"clipboard": entry}, {}),
            ([], {"primary": entry}, {"paste_mode": "clipboard-safe"}),
            ([], {"clipboard": entry}, {"paste_mode": "clipboard-safe"}),
            ([], {"primary": entry, "deaf": True}, {}),
        ):
            with self.subTest(args=args, state=list(state)):
                fake = self.fake("niri", **state)
                self.assertEqual(self.check(*args, **config)[0], 0)
                self.assertEqual(fake.clipboard, html_entry(test_desktop.NEW, self.PATCHED))
        fake = self.fake("niri", clipboard=entry, windows=self.TERMINAL)
        self.check("--mode", "clipboard")
        self.assertEqual(fake.clipboard, text_entry(test_desktop.NEW))

    def test_the_old_clipboard_keeps_both_formats(self) -> None:
        old = html_entry("alt", "<i>alt</i>")
        for kind in ("niri", "x11"):
            fake = self.fake(kind, clipboard=old)
            self.check()
            self.assertEqual(fake.clipboard, old)
        fake = self.fake("niri", clipboard=old, owner_works=False)
        self.check()
        self.assertEqual(fake.clipboard, text_entry("alt"))
        self.assertEqual(len(self.owners(fake)), 1)  # it isn't tried again and again

    def test_backup_restore_and_limits(self) -> None:
        self.fake("niri", clipboard=html_entry("alt", "<i>alt</i>"))
        self.assertEqual(WlClipboard().backup(), Snapshot(True, False, TEXT_TYPES[1], b"alt", html=b"<i>alt</i>"))
        with mock.patch.object(clipboard_module, "MAX_BACKUP_BYTES", 5):
            self.assertEqual(WlClipboard().backup().html, b"")
            self.assertEqual(WlClipboard().html(), "")

    def test_a_password_is_never_read(self) -> None:
        entry = html_entry("geheim", "<b>geheim</b>")
        fake = self.fake("niri", clipboard={**entry, "types": [*entry["types"], test_desktop.SECRET_MARK]})
        self.assertEqual(WlClipboard().html(), "")
        self.assertTrue(WlClipboard().backup().sensitive)
        self.assertFalse([call for call in fake.calls if "--no-newline" in call])

    def test_other_encodings(self) -> None:
        for data, text in (
            ("<b>ä</b>".encode("utf-16"), "<b>ä</b>"), ("<b>ä</b>\0".encode(), "<b>ä</b>"),
            ("ä".encode("latin-1"), ""), ("ä".encode("utf-16-le"), ""),
        ):
            with (
                mock.patch.object(WlClipboard, "_types", return_value=(["text/html"], "")),
                mock.patch.object(WlClipboard, "_read", return_value=data),
            ):
                self.assertEqual(WlClipboard().html(), text)

    def test_xsel_copies_plain_text(self) -> None:
        fake = self.fake("x11", "xsel")
        self.assertTrue(Xsel().set_html("<b>a</b>", "a"))
        self.assertEqual((fake.clipboard, Xsel().html(), self.owners(fake)), (text_entry("a"), "", []))


# ----- the process that owns the clipboard -----


class Compositor:
    """Just enough of a Wayland compositor for one client that copies something."""

    def __init__(self, path: str, *interfaces: str, answers: bool = True) -> None:
        self.interfaces, self.answers = interfaces, answers
        self.offers: list[str] = []
        self.destroyed: list[int] = []
        self.selected = threading.Event()
        self.gone = threading.Event()
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(path)
        self.listener.listen()
        self.listener.settimeout(10)
        self.client: socket.socket | None = None
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def event(self, target: int, opcode: int, body: bytes = b"", fds: tuple[int, ...] = ()) -> None:
        socket.send_fds(self.client, [struct.pack("=II", target, len(body) + 8 << 16 | opcode) + body], fds)

    @staticmethod
    def string(text: str) -> bytes:
        data = text.encode() + b"\0"
        return struct.pack("=I", len(data)) + data + b"\0" * (-len(data) % 4)

    def serve(self) -> None:
        self.client = self.listener.accept()[0]
        kinds = {1: "display"}
        with self.client.makefile("rb") as stream:
            while header := stream.read(8):
                target, size = struct.unpack("=II", header)
                body, opcode = stream.read((size >> 16) - 8), size & 0xFFFF
                last = struct.unpack("=I", body[-4:])[0] if body else 0
                kind = kinds.get(target)
                if not self.answers:
                    continue
                if (kind, opcode) == ("display", 0):
                    self.event(last, 0, b"\0" * 4)
                elif (kind, opcode) == ("display", 1):
                    kinds[last] = "registry"
                    for name, interface in enumerate(self.interfaces, 1):
                        self.event(last, 0, struct.pack("=I", name) + self.string(interface) + struct.pack("=I", 1))
                elif (kind, opcode) == ("registry", 0):
                    name = struct.unpack_from("=I", body)[0]
                    kinds[last] = "seat" if self.interfaces[name - 1] == "wl_seat" else "manager"
                elif (kind, opcode) == ("manager", 0):
                    kinds[last], self.source = "source", last
                elif (kind, opcode) == ("manager", 1):
                    kinds[struct.unpack_from("=I", body)[0]] = "device"
                elif (kind, opcode) == ("source", 0):
                    self.offers.append(body[4:].rstrip(b"\0").decode())
                elif (kind, opcode) == ("device", 0):
                    self.device = target
                    # Someone highlights text, which every client gets to know.
                    self.event(target, 0, struct.pack("=I", 0xFF000000))
                    self.event(target, 3, struct.pack("=I", 0xFF000000))
                    self.selected.set()
                elif target == 0xFF000000 and opcode == 1:
                    self.destroyed.append(target)
        self.gone.set()

    def request(self, mime_type: str) -> int:
        reader, writer = os.pipe()
        self.event(self.source, 0, self.string(mime_type), (writer,))
        os.close(writer)
        return reader

    def paste(self, mime_type: str) -> bytes:
        with open(self.request(mime_type), "rb") as pipe:
            return pipe.read()

    def close(self) -> None:
        self.listener.close()
        if self.client:
            self.client.close()


class OwnerTests(unittest.TestCase):
    """The real process against a stand-in for the compositor."""

    NEW = "ext_data_control_manager_v1"
    OLD = "zwlr_data_control_manager_v1"

    def compositor(self, *interfaces: str, **options: bool) -> Compositor:
        directory = self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))  # the path has to be short
        compositor = Compositor(f"{directory}/wayland-9", *interfaces, **options)
        self.addCleanup(compositor.close)
        self.enterContext(mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": directory, "WAYLAND_DISPLAY": "wayland-9"}))
        os.environ.pop("WAYLAND_SOCKET", None)
        return compositor

    def test_both_formats_until_something_else_is_copied(self) -> None:
        html, plain = "<b>Hällo</b>", "Hällo" * 100_000  # more than fits into a pipe
        for interface in (self.NEW, self.OLD):
            with self.subTest(interface):
                compositor = self.compositor("wl_compositor", "wl_seat", interface)
                self.assertTrue(WlClipboard()._write_both(html.encode(), plain.encode()))
                self.assertTrue(compositor.selected.is_set())
                self.assertEqual(
                    compositor.offers,
                    ["text/html", "text/plain;charset=utf-8", "text/plain", "UTF8_STRING", "STRING", "TEXT"],
                )
                slow = compositor.request("text/plain")  # an app that doesn't read blocks nobody
                self.assertEqual(compositor.paste("text/html").decode(), html)
                self.assertEqual(compositor.paste("text/plain").decode(), plain)
                compositor.event(compositor.source, 1)
                with open(slow, "rb") as pipe:
                    self.assertEqual(len(pipe.read()), len(plain.encode()))
                self.assertTrue(compositor.gone.wait(10))  # the process has ended
                self.assertEqual(compositor.destroyed, [0xFF000000])

    def test_it_gives_up_where_it_cant_work(self) -> None:
        for interfaces, answers in ((("wl_seat",), True), ((self.NEW,), True), (("wl_seat", self.NEW), False)):
            with self.subTest(interfaces=interfaces, answers=answers):
                compositor = self.compositor(*interfaces, answers=answers)
                clipboard = WlClipboard()
                started = time.monotonic()
                with mock.patch.object(clipboard, "_write", return_value=True) as write:
                    self.assertTrue(clipboard.set_html("<b>a</b>", "a"))
                    write.assert_called_once_with(b"a", "text/plain;charset=utf-8")
                self.assertLess(time.monotonic() - started, 5)
                self.assertTrue(compositor.gone.wait(10))  # and can't take the clipboard later
                self.assertFalse(compositor.selected.is_set())

    def test_without_a_display(self) -> None:
        nowhere = {"WAYLAND_DISPLAY": "/nonexistent/wayland", "DISPLAY": ":nonexistent"}
        with mock.patch.dict(os.environ, nowhere):
            for clipboard in (WlClipboard(), Xclip()):
                self.assertFalse(clipboard._write_both(b"<b>a</b>", b"a"))


if __name__ == "__main__":
    unittest.main()
