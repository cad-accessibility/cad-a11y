"""Main menu, generic device connect, optional sensors, and footer (#145).

The page used to open straight onto a flat, always-visible list of every
control and every device section. This restructures the default main page to
what #145 asks for: a Main/About/Help/Settings menu, a single "Connect to
device" / "Disconnect" pair up front (proxying to whichever of Monarch/DotPad
is selected), the Trinkey Slider and WitMotion IMU sections hidden unless
turned on in Settings, and a footer with GitHub/bug-report links plus a
"Funded by" row.

Parsing is stdlib-only, matching test_live_regions.py / test_message_window.py:
no package.json, no JS runner, and bs4/lxml are not in requirements.txt.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

VIEWER_HTML = Path(__file__).resolve().parent.parent / "accessible-3d-viewer.html"
VIEWER_JS = Path(__file__).resolve().parent.parent / "static" / "js" / "viewer.js"
DOTPAD_JS = Path(__file__).resolve().parent.parent / "static" / "js" / "dotpad-integration.js"
MONARCH_HID_JS = Path(__file__).resolve().parent.parent / "static" / "js" / "monarch-hid.js"


class _ElementCollector(HTMLParser):
    """Collect every start tag's id / tag / class / attrs, like test_live_regions.py."""

    def __init__(self) -> None:
        super().__init__()
        self.elements: list[dict] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrib = dict(attrs)
        self.elements.append(
            {
                "tag": tag,
                "id": attrib.get("id"),
                "class": attrib.get("class", ""),
                "hidden": "hidden" in attrib,
                "href": attrib.get("href"),
                "tabindex": attrib.get("tabindex"),
            }
        )


def _by_id() -> dict[str, dict]:
    collector = _ElementCollector()
    collector.feed(VIEWER_HTML.read_text(encoding="utf-8"))
    return {el["id"]: el for el in collector.elements if el["id"]}


def _all_elements() -> list[dict]:
    collector = _ElementCollector()
    collector.feed(VIEWER_HTML.read_text(encoding="utf-8"))
    return collector.elements


# ---------------------------------------------------------------------------
# Main menu
# ---------------------------------------------------------------------------


def test_nav_has_about_help_settings_and_the_connect_pair():
    by_id = _by_id()
    for button_id in ("device-connect-btn", "device-disconnect-btn", "nav-about-btn", "nav-help-btn", "nav-settings-btn"):
        assert by_id.get(button_id) is not None, f"expected a #{button_id} in the main menu"
        assert by_id[button_id]["tag"] == "button"


def test_help_button_opens_the_same_dialog_as_pressing_h():
    js = VIEWER_JS.read_text(encoding="utf-8")
    assert "navHelpBtn.addEventListener('click', openShortcutsDialog)" in js


def test_there_is_no_dedicated_main_nav_button():
    # There was a standalone "Main" button in the nav; it's gone by design now
    # (clicking outside a dialog's content is the escape hatch instead — see
    # test_clicking_outside_a_dialog_closes_it_and_refocuses_main_content).
    by_id = _by_id()
    assert "nav-main-btn" not in by_id
    js = VIEWER_JS.read_text(encoding="utf-8")
    assert "navMainBtn" not in js


def test_clicking_outside_a_dialog_closes_it_and_refocuses_main_content():
    # The shared makeInfoDialogController (used by Help/About/Settings) treats a
    # click on the dialog element itself (i.e. not on any of its descendants) as
    # a backdrop click, since a native <dialog> occupies the full viewport once
    # open — this replaces the old dedicated "Main" button as the escape hatch.
    js = VIEWER_JS.read_text(encoding="utf-8")
    assert "if (e.target !== dialog) return;" in js
    assert "dialog.close();" in js
    assert "mainContent.focus();" in js


# ---------------------------------------------------------------------------
# About / Settings dialogs — same accessible pattern as the shortcuts dialog
# ---------------------------------------------------------------------------


def test_about_and_settings_dialogs_share_the_shortcuts_dialog_pattern():
    by_id = _by_id()
    for dialog_id, heading_id in (
        ("about-dialog", "about-heading"),
        ("settings-dialog", "settings-heading"),
        ("shortcuts-dialog", "shortcuts-heading"),
    ):
        dialog = by_id.get(dialog_id)
        assert dialog is not None, f"expected a #{dialog_id}"
        assert dialog["tag"] == "dialog"
        assert "info-dialog" in dialog["class"]

        heading = by_id.get(heading_id)
        assert heading is not None, f"expected a #{heading_id}"
        assert heading["tabindex"] == "-1", (
            "a read-only dialog should focus its own heading on open, not the "
            "first interactive control (ARIA APG dialog pattern)"
        )


def test_about_dialog_has_the_expected_copy():
    html = VIEWER_HTML.read_text(encoding="utf-8")
    assert "The CAD accessibility project is an open source effort" in html
    assert "github.com/cad-accessibility" in html


def test_settings_dialog_has_slider_and_cube_checkboxes():
    by_id = _by_id()
    for checkbox_id in ("settings-enable-slider", "settings-enable-cube"):
        checkbox = by_id.get(checkbox_id)
        assert checkbox is not None, f"expected a #{checkbox_id}"
        assert checkbox["tag"] == "input"


def test_shared_dialog_controller_is_used_for_all_three_dialogs():
    js = VIEWER_JS.read_text(encoding="utf-8")
    assert "function makeInfoDialogController(" in js
    assert "makeInfoDialogController(shortcutsDialog, shortcutsHeading)" in js
    assert "makeInfoDialogController(aboutDialog, aboutHeading)" in js
    assert "makeInfoDialogController(settingsDialog, settingsHeading)" in js


# ---------------------------------------------------------------------------
# Optional add-on sensors (Slider / Cube) hidden unless enabled in Settings
# ---------------------------------------------------------------------------


def test_trinkey_and_witmotion_sections_start_hidden():
    by_id = _by_id()
    for section_id in ("trinkey-section", "witmotion-section"):
        section = by_id.get(section_id)
        assert section is not None, f"expected a #{section_id}"
        assert section["hidden"], f"#{section_id} should be hidden by default (#145)"


def test_settings_checkboxes_toggle_the_matching_section():
    js = VIEWER_JS.read_text(encoding="utf-8")
    assert "settingsSliderCheckbox.addEventListener('change'" in js
    assert "settingsCubeCheckbox.addEventListener('change'" in js
    assert "trinkeySection" in js
    assert "witmotionSection" in js


def test_optional_sensor_visibility_is_persisted():
    js = VIEWER_JS.read_text(encoding="utf-8")
    assert "SETTINGS_SLIDER_VISIBLE_KEY" in js
    assert "SETTINGS_CUBE_VISIBLE_KEY" in js
    assert "window.localStorage.setItem(storageKey" in js


def test_debug_panel_and_bbox_sections_start_hidden():
    by_id = _by_id()
    for section_id in ("debug-panel-section", "bbox-section"):
        section = by_id.get(section_id)
        assert section is not None, f"expected a #{section_id}"
        assert section["hidden"], f"#{section_id} should be hidden by default (#145)"


def test_debug_panel_and_bbox_checkboxes_have_unique_ids():
    # Regression check: these two were previously copy-pasted from the Slider/Cube
    # checkboxes above them and kept the same ids, so getElementById could only
    # ever find the first pair and the Debugging checkboxes did nothing at all.
    by_id = _by_id()
    for checkbox_id in ("settings-enable-debug-panel", "settings-enable-bbox"):
        checkbox = by_id.get(checkbox_id)
        assert checkbox is not None, f"expected a #{checkbox_id}"
        assert checkbox["tag"] == "input"

    html = VIEWER_HTML.read_text(encoding="utf-8")
    assert html.count('id="settings-enable-slider"') == 1
    assert html.count('id="settings-enable-cube"') == 1
    assert html.count('id="settings-enable-debug-panel"') == 1
    assert html.count('id="settings-enable-bbox"') == 1


def test_debug_panel_and_bbox_checkboxes_toggle_the_matching_section():
    js = VIEWER_JS.read_text(encoding="utf-8")
    assert "settingsDebugPanelCheckbox.addEventListener('change'" in js
    assert "settingsBboxCheckbox.addEventListener('change'" in js
    assert "debugPanelSection" in js
    assert "bboxSection" in js
    assert "SETTINGS_DEBUG_PANEL_VISIBLE_KEY" in js
    assert "SETTINGS_BBOX_VISIBLE_KEY" in js


# ---------------------------------------------------------------------------
# Output Device — moved from the main interface into Settings
# ---------------------------------------------------------------------------


def test_output_device_radios_live_inside_the_settings_dialog():
    html = VIEWER_HTML.read_text(encoding="utf-8")
    settings_start = html.index('id="settings-dialog"')
    settings_end = html.index("</dialog>", settings_start)
    settings_markup = html[settings_start:settings_end]
    for radio_id in ("output-device-monarch", "output-device-dotpad"):
        assert f'id="{radio_id}"' in settings_markup, f"expected #{radio_id} inside the Settings dialog"

    assert "output-device-heading" not in html, (
        "the old standalone Output Device section should be gone from the main interface"
    )


def test_output_device_has_no_auto_option():
    # There's no browser API that can "auto-detect" which device to connect to
    # (Monarch is Web HID, DotPad is Web Bluetooth) — connecting to one *is* the
    # choice now, so Auto was removed (#145) in favor of a successful connect
    # selecting its own radio directly.
    html = VIEWER_HTML.read_text(encoding="utf-8")
    assert "output-device-auto" not in html
    assert 'value="auto"' not in html

    js = VIEWER_JS.read_text(encoding="utf-8")
    assert "currentOutputDevice = 'monarch';" in js
    assert "currentOutputDevice = 'dotpad';" in js


# ---------------------------------------------------------------------------
# Generic "Connect to device" / "Disconnect"
# ---------------------------------------------------------------------------


def test_device_connect_section_has_a_hidden_disconnect_button():
    by_id = _by_id()
    connect_btn = by_id.get("device-connect-btn")
    disconnect_btn = by_id.get("device-disconnect-btn")
    assert connect_btn is not None and connect_btn["tag"] == "button"
    assert disconnect_btn is not None and disconnect_btn["tag"] == "button"
    assert disconnect_btn["hidden"], "Disconnect should be hidden until a device connects (#145)"


def test_generic_connect_calls_device_logic_directly_for_the_selected_output_device():
    # There is no per-device Connect button in the page anymore (Monarch USB and
    # DotPad each removed their standalone sections), so the generic button must
    # call the device modules' exposed connect functions directly rather than
    # proxy through a .click() on a button that no longer exists.
    js = VIEWER_JS.read_text(encoding="utf-8")
    assert "deviceConnectBtn.addEventListener('click'" in js
    assert "window.connectDotpad?.()" in js
    assert "window.connectMonarchHid?.()" in js


def test_generic_disconnect_calls_device_logic_directly_for_whichever_is_connected():
    js = VIEWER_JS.read_text(encoding="utf-8")
    assert "deviceDisconnectBtn.addEventListener('click'" in js
    assert "window.disconnectMonarchHid?.()" in js
    assert "window.disconnectDotpad?.()" in js


def test_monarch_hid_js_exposes_connect_and_disconnect_directly():
    js = MONARCH_HID_JS.read_text(encoding="utf-8")
    assert "window.connectMonarchHid = connectMonarchHid;" in js
    assert "window.disconnectMonarchHid = disconnectMonarchHid;" in js
    # No DOM button to depend on anymore — regression check against reintroducing
    # an unconditional addEventListener on a since-removed element.
    assert "getElementById('monarch-hid-connect-btn')" not in js
    assert "getElementById('monarch-hid-disconnect-btn')" not in js


def test_dotpad_integration_js_exposes_connect_and_disconnect_directly():
    js = DOTPAD_JS.read_text(encoding="utf-8")
    assert "window.connectDotpad = connectDotpad;" in js
    assert "window.disconnectDotpad = disconnectDotpad;" in js
    assert "getElementById('dotpad-scan-ble-btn')" not in js
    assert "getElementById('dotpad-disconnect-btn')" not in js


def test_dotpad_integration_reports_connection_state_to_viewer():
    js = DOTPAD_JS.read_text(encoding="utf-8")
    assert js.count("window.setDotpadConnected?.(") >= 3, (
        "expected the DotPad module to report connect, manual disconnect, and "
        "unexpected disconnect to the generic connect/disconnect UI"
    )


def test_monarch_connect_state_updates_the_generic_ui():
    js = VIEWER_JS.read_text(encoding="utf-8")
    assert "function setMonarchHidConnected(connected) {" in js
    assert "updateGenericDeviceConnectUI();" in js


# ---------------------------------------------------------------------------
# Footer
# ---------------------------------------------------------------------------


def test_footer_links_to_github_and_bug_report():
    elements = _all_elements()
    footer_present = any(el["tag"] == "footer" for el in elements)
    assert footer_present, "expected a <footer> element"

    hrefs = [el["href"] for el in elements if el["tag"] == "a"]
    assert "https://github.com/cad-accessibility" in hrefs
    assert "https://github.com/cad-accessibility/cad-a11y/issues" in hrefs


def test_footer_funded_by_row_links_to_nsf_and_create():
    html = VIEWER_HTML.read_text(encoding="utf-8")
    assert "Funded by" in html

    elements = _all_elements()
    hrefs = [el["href"] for el in elements if el["tag"] == "a"]
    assert "https://nsf.gov" in hrefs
    assert "https://create.uw.edu" in hrefs


# ---------------------------------------------------------------------------
# Feedback without a GitHub account (#223)
# ---------------------------------------------------------------------------

def _address_like(text: str) -> list[str]:
    import re
    return re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text)


def test_the_page_and_its_script_hold_no_address_a_crawler_could_harvest():
    """The feedback address is put together in the browser, so neither the HTML
    nor viewer.js contains it as written. The consent dialog's examples, at the
    reserved example domains, are the only addresses in the page."""
    html = VIEWER_HTML.read_text(encoding="utf-8")
    found = _address_like(html)
    assert "you@example.com" in found
    assert all(address.split("@", 1)[1].split(".")[0] == "example" for address in found), found
    assert _address_like(VIEWER_JS.read_text(encoding="utf-8")) == []


def test_the_footer_and_help_dialog_have_a_place_for_the_address():
    """Hidden until viewer.js fills them in, so nothing reads as an empty link."""
    collector = _ElementCollector()
    collector.feed(VIEWER_HTML.read_text(encoding="utf-8"))
    links = [el for el in collector.elements if el["tag"] == "a" and "contact-email" in el["class"].split()]
    assert len(links) == 2, "expected the footer's link and the help dialog's"
    reveals = [el for el in collector.elements if "contact-email-reveal" in el["class"].split()]
    assert reveals and all(el["hidden"] for el in reveals)


def test_the_script_fills_in_a_link_a_screen_reader_can_read_out_of_context():
    js = VIEWER_JS.read_text(encoding="utf-8")
    assert "function fillInContactAddress()" in js
    assert "\nfillInContactAddress();" in js
    assert "mailto:" in js
    html = VIEWER_HTML.read_text(encoding="utf-8")
    assert 'data-label="Email feedback to"' in html


def test_report_a_bug_says_where_it_goes():
    html = VIEWER_HTML.read_text(encoding="utf-8")
    assert "<span>Report a bug on GitHub</span>" in html
    assert "<h3>Problems and feedback</h3>" in html


# ---------------------------------------------------------------------------
# What the viewer says before anyone connects a display (#232)
# ---------------------------------------------------------------------------

def _start_tag(element_id: str) -> str:
    match = re.search(rf'<[a-z]+[^>]*\bid="{element_id}"[^>]*>', VIEWER_HTML.read_text(encoding="utf-8"))
    assert match, f"#{element_id} not found"
    return match.group(0)


def test_the_browser_and_focus_mode_notes_come_before_the_connect_button():
    html = VIEWER_HTML.read_text(encoding="utf-8")
    connect = html.index('id="device-connect-btn"')
    assert html.index('id="browser-support-note"') < connect
    assert html.index('id="focus-mode-note"') < connect


def test_the_browser_note_starts_hidden_and_the_focus_mode_note_does_not():
    """Chrome and Edge can connect, so the browser note is only revealed in a
    browser that cannot. Focus mode matters in every browser."""
    by_id = _by_id()
    assert by_id["browser-support-note"]["hidden"]
    assert not by_id["focus-mode-note"]["hidden"]


def test_connect_is_described_by_the_focus_mode_note_until_it_has_had_focus():
    """In Jen's words (#244 review), and read with Connect only until Connect has
    had focus once in this browser: it was long, and read on every focus in
    every mode."""
    assert 'aria-describedby="focus-mode-note"' in _start_tag("device-connect-btn")
    html = VIEWER_HTML.read_text(encoding="utf-8")
    note = html[html.index('id="focus-mode-note"'):]
    assert " ".join(note[note.index(">") + 1:note.index("</p>")].split()) == (
        "Use with focus mode (NVDA) or forms mode (JAWS)."
    )
    js = VIEWER_JS.read_text(encoding="utf-8")
    once = re.search(r"function describeConnectWithFocusNoteOnce\(\) \{.*?\n\}", js, re.DOTALL)
    assert once, "describeConnectWithFocusNoteOnce not found"
    assert "window.localStorage.getItem(FOCUS_NOTE_HEARD_KEY) === '1'" in once.group(0)
    assert "id !== 'focus-mode-note'" in once.group(0)
    assert "addEventListener('focus'" in once.group(0) and "{ once: true }" in once.group(0)
    assert "\ndescribeConnectWithFocusNoteOnce();" in js


def test_the_browser_is_judged_by_the_apis_that_connect_a_display():
    """Web HID for the Monarch and Web Bluetooth for the DotPad, rather than the
    browser's name, so a Chromium browser that has them is not told to switch."""
    js = VIEWER_JS.read_text(encoding="utf-8")
    problem = re.search(r"function browserConnectProblem\(\) \{.*?\n\}", js, re.DOTALL)
    assert problem, "browserConnectProblem not found"
    assert "'hid' in navigator" in problem.group(0)
    assert "'bluetooth' in navigator" in problem.group(0)
    assert "userAgent" not in problem.group(0)
    # Over plain http neither API exists in any browser, so the address is
    # checked first and the note says what to do about it (#244 review).
    secure = problem.group(0).index("if (!window.isSecureContext) {")
    assert secure < problem.group(0).index("'hid' in navigator")
    assert "Open it over https, or at localhost on this computer." in problem.group(0)
    body = re.search(r"function noteWhenThisBrowserCannotConnect\(\) \{.*?\n\}", js, re.DOTALL)
    assert body, "noteWhenThisBrowserCannotConnect not found"
    assert "browserConnectProblem()" in body.group(0)
    assert "aria-describedby" in body.group(0), "Connect is not described by the note"
    assert "\nnoteWhenThisBrowserCannotConnect();" in js


def test_a_browser_that_cannot_connect_says_so_in_a_dialog():
    """The note by Connect was easy to miss in Firefox (Josh's alpha review). A
    dialog says the same, once per browser before the tutorial starts, and
    whenever Connect is pressed in that browser."""
    by_id = _by_id()
    assert by_id["browser-support-dialog"]["tag"] == "dialog"
    assert by_id["browser-support-heading"]["tabindex"] == "-1"
    assert by_id["browser-support-ok-btn"]["tag"] == "button"
    html = VIEWER_HTML.read_text(encoding="utf-8")
    dialog = html[html.index('id="browser-support-dialog"'):]
    assert dialog.index('aria-labelledby="browser-support-heading"') < dialog.index(">")
    js = VIEWER_JS.read_text(encoding="utf-8")
    once = re.search(r"window\.showBrowserNoteOnce = function \(then\) \{.*?\n\};", js, re.DOTALL)
    assert once, "showBrowserNoteOnce not found"
    assert "BROWSER_NOTE_SHOWN_KEY" in once.group(0) and "openBrowserNote(then);" in once.group(0)
    assert "if (shown || !browserConnectProblem()) {" in once.group(0)
    opener = re.search(r"function openBrowserNote\(then\) \{.*?\n\}", js, re.DOTALL)
    assert opener, "openBrowserNote not found"
    assert "browserSupportDialog.addEventListener('close', () => then(), { once: true });" in opener.group(0)
    click = js[js.index("deviceConnectBtn.addEventListener('click', () => {"):]
    assert click.index("if (openBrowserNote()) return;") < click.index("window.connectDotpad?.();")
    # The tutorial starts on consent settling, so the dialog comes first.
    settle = html[html.index("function settleConsent(reason, consentGiven) {"):]
    settle = settle[:settle.index("\n        }\n")]
    assert "window.showBrowserNoteOnce(settled);" in settle


VIEWER_CSS = Path(__file__).resolve().parent.parent / "static" / "css" / "viewer.css"


def _hidden_classes() -> set[str]:
    """Classes on elements the page ships with the hidden attribute."""
    import re

    classes: set[str] = set()
    for tag in re.finditer(r"<[a-z]+\b[^>]*>", VIEWER_HTML.read_text(encoding="utf-8")):
        text = tag.group(0)
        if not re.search(r"\shidden(?=[\s>])", text):
            continue
        match = re.search(r'class="([^"]+)"', text)
        if match:
            classes.update(match.group(1).split())
    return classes


def test_no_class_rule_shows_an_element_the_page_hides():
    """A class that sets display:grid, flex or block overrides the browser's own
    [hidden] { display: none }, so an element shipped hidden shows anyway unless
    the class also honours [hidden]. That is how "Left view: -- Right view: --"
    sat above the preview in every layout. Only rules that style the class
    itself count; a rule scoped under a page state (body.study-ui ...) reveals
    on purpose."""
    import re

    css = VIEWER_CSS.read_text(encoding="utf-8")
    offenders = []
    for cls in sorted(_hidden_classes()):
        pattern = rf"(?m)^\s*\.{re.escape(cls)}(?![\w-])\s*(?:,[^{{]*)?\{{([^}}]*)\}}"
        sets_display = any(
            re.search(r"display\s*:\s*(?!none)", body) for body in re.findall(pattern, css)
        )
        if sets_display and not re.search(rf"\.{re.escape(cls)}\[hidden\]", css):
            offenders.append(cls)
    assert not offenders, f"these classes override [hidden]: {offenders}"


def test_the_side_by_side_labels_stay_hidden_outside_side_by_side():
    css = VIEWER_CSS.read_text(encoding="utf-8")
    assert ".side-by-side-axis-labels[hidden]" in css
    assert "side-by-side-axis-labels" in _hidden_classes()


# ---------------------------------------------------------------------------
# The display buttons in the keyboard shortcuts dialog (Carlos, after the alpha)
# ---------------------------------------------------------------------------


def _shortcuts_section(section_id: str) -> str:
    html = VIEWER_HTML.read_text(encoding="utf-8")
    start = html.index(f'id="{section_id}"')
    return html[start:html.index("</div>", start)]


def _help_forms(button: str) -> list[str]:
    """How the dialog writes a button the tutorial's key table names."""
    dots = re.fullmatch(r"dots? ([1-6](?: [1-6])*)", button)
    if dots:
        word = "Dot" if " " not in dots.group(1) else "Dots"
        return [f"<kbd>{word} {dots.group(1)}</kbd>", f"(dots {dots.group(1)})"]
    letter = re.fullmatch(r"braille ([a-z])", button)
    if letter:
        return [f"<kbd>{letter.group(1)}</kbd>"]
    named = {
        "the left panning key": ["<kbd>LP</kbd>"],
        "the right panning key": ["<kbd>RP</kbd>"],
        "function key 1": ["<kbd>F1</kbd>"],
        "function key 4": ["<kbd>F4</kbd>"],
        "Space": ["<kbd>Space</kbd>"],
    }
    if button in named:
        return named[button]
    if "D-pad" in button:
        return ["<kbd>D-pad</kbd>"]
    if button == "the function and panning keys":
        return ["<kbd>LP</kbd>"]
    raise AssertionError(f"no help form for {button!r}")


def test_each_display_has_a_hidden_section_in_the_shortcuts_dialog():
    html = VIEWER_HTML.read_text(encoding="utf-8")
    dialog_start = html.index('id="shortcuts-dialog"')
    dialog_end = html.index("</dialog>", dialog_start)
    by_id = _by_id()
    for section_id in ("dotpad-shortcuts-section", "monarch-shortcuts-section"):
        assert dialog_start < html.index(f'id="{section_id}"') < dialog_end
        assert by_id[section_id]["hidden"], f"{section_id} shows before a display connects"


def test_a_display_section_shows_only_while_that_display_is_connected():
    js = VIEWER_JS.read_text(encoding="utf-8")
    sync = js[js.index("function syncDisplayShortcuts()"):]
    sync = sync[:sync.index("\n}\n")]
    assert "dotpadShortcutsSection.hidden = !dotpadConnected;" in sync
    assert "monarchShortcutsSection.hidden = !monarchHidConnected;" in sync
    for setter in ("function setMonarchHidConnected(", "function setDotpadConnected("):
        body = js[js.index(setter):]
        body = body[:body.index("\n}\n")]
        assert "syncDisplayShortcuts();" in body, f"{setter} does not update the dialog"


def test_the_display_sections_list_every_button_the_key_table_names():
    """The tutorial's key table is checked against dotpad-integration.js and
    monarch-hid.js (test_tutorial_lessons.py), so a button there and missing
    here is one the dialog forgot."""
    from app import tutorial_lessons as tl

    for device, section_id in (("dotpad", "dotpad-shortcuts-section"), ("monarch", "monarch-shortcuts-section")):
        section = _shortcuts_section(section_id)
        for name, entry in tl.KEYS.items():
            button = entry[device]
            if not button or name.startswith("pattern_"):
                continue
            forms = _help_forms(button)
            assert any(form in section for form in forms), f"{device} section is missing {name}: {button!r}"
