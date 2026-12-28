"""The viewer's half of the scale ruler (#265): Q, the Settings, what is said and
when, and the Units setting that the ruler and the slice distance (#264) share.

The pure functions run in node as tests/test_slice_distance_readout.py does; the
wiring is read from the source as tests/test_axis_mode.py does for M.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def _js() -> str:
    return (ROOT / "static" / "js" / "viewer.js").read_text(encoding="utf-8")


def _html() -> str:
    return (ROOT / "accessible-3d-viewer.html").read_text(encoding="utf-8")


def _code_only(source: str) -> str:
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.DOTALL)
    return re.sub(r"(?m)//.*$", "", source)


def _function(name: str) -> str:
    js = _js()
    start = js.index(f"function {name}(")
    return _code_only(js[start:js.index("\n}\n", start)])


def _source_of(*names: str) -> str:
    js = _js()
    out = []
    for name in names:
        if f"function {name}(" in js:
            start = js.index(f"function {name}(")
            out.append(js[start:js.index("\n}\n", start) + 2])
        else:
            start = js.index(f"const {name} = ")
            out.append(js[start:js.index("\n};\n", start) + 3])
    return "\n".join(out)


def _run(setup: str, expression: str):
    script = f"{setup}\nconsole.log(JSON.stringify({expression}));"
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(done.stdout)


needs_node = pytest.mark.skipif(NODE is None, reason="runs the viewer's own functions in node")


# --- The distance, in either unit -----------------------------------------------------------


def _distances(cases, units="mm", unit_word=True):
    setup = f"const viewerState = {{ units: {json.dumps(units)}, sayDistanceUnit: {json.dumps(unit_word)} }};\n"
    setup += _source_of("distanceText")
    return _run(setup, f"{json.dumps(cases)}.map(([mm, spoken]) => distanceText(mm, spoken))")


@needs_node
def test_millimetres_are_said_as_before_at_one_decimal_in_speech_and_braille():
    cases = [[12.34, False], [12.34, True], [-3.5, False], [-3.5, True], [0, True], [-0.04, True]]
    assert _distances(cases) == ["12.3mm", "12.3mm", "minus 3.5mm", "minus 3.5mm", "0mm", "0mm"]


@needs_node
def test_inches_are_two_decimals_with_in_written_and_inches_spoken():
    cases = [[12, False], [12, True], [25.4, False], [25.4, True], [-50.8, False], [-50.8, True],
             [38.1, False], [38.1, True], [0, True]]
    assert _distances(cases, "in") == [
        "0.47in", "0.47 inches", "1in", "1 inch", "minus 2in", "minus 2 inches",
        "1.5in", "1.5 inches", "0 inches",
    ]


@needs_node
def test_the_unit_word_can_still_be_left_off_in_either_unit():
    assert _distances([[12.34, False]], "mm", False) == ["12.3"]
    assert _distances([[12, False], [12, True]], "in", False) == ["0.47", "0.47"]


@needs_node
def test_the_braille_spelling_of_a_spoken_distance_is_in():
    spoken = ["Depth 40%, 0.47 inches", "40%, 1 inch", "Depth 40%, minus 2 inches", "Depth 40%, 12mm", "2 inchworms"]
    text = _run(_source_of("brailleSpelling"), f"{json.dumps(spoken)}.map(brailleSpelling)")
    assert text == ["Depth 40%, 0.47in", "40%, 1in", "Depth 40%, minus 2in", "Depth 40%, 12mm", "2 inchworms"]


def test_every_spoken_distance_asks_for_the_spoken_form_and_the_displays_do_not():
    announce = _function("announceDepthValue")
    assert "distanceText(mm, true)" in announce
    where = _function("announceWhereAmI")
    assert "distanceText(mm, true)" in where and "distanceText(mm)" in where
    assert "sliceDistanceText(viewerState.currentSliceDepth, true)" in _function("applyRelativeRotation")
    controls = _function("refreshDepthControls")
    assert "sliceDistanceText(depth, true)" in controls and "sliceDistanceText(depth)" in controls
    assert "sliceDistanceText(viewerState.currentSliceDepth)" in _function("refreshStatusBar")
    assert "brailleSpelling(message)" in _function("announceParameterValue")


# --- What the ruler says ----------------------------------------------------------------------

PHRASES = ("rulerValueWords", "rulerValueShort", "RULER_NOT_DRAWN", "rulerOnMessage", "rulerChange",
           "rulerBrailleLines")


def _shown(value="10", unit="mm", corner="bottom left", covers=False):
    return {"status": "shown", "value": float(value), "value_text": value, "unit": unit, "dots": 14,
            "corner": corner, "covers_model": covers}


def _phrase(expression):
    return _run(_source_of(*PHRASES), expression)


@needs_node
@pytest.mark.parametrize("value, unit, words", [
    ("10", "mm", "10 millimetres"), ("1", "mm", "1 millimetre"), ("7.5", "mm", "7.5 millimetres"),
    ("1", "in", "1 inch"), ("0.75", "in", "0.75 inches"), ("1.5", "in", "1.5 inches"),
    ("0.1", "mm", "0.1 millimetres"),
])
def test_the_words_are_singular_only_for_exactly_one(value, unit, words):
    assert _phrase(f"rulerValueWords({json.dumps(_shown(value, unit))})") == words


@needs_node
def test_turning_it_on_says_the_value_and_the_corner_and_whether_it_covers_the_model():
    assert _phrase(f"rulerOnMessage({json.dumps(_shown())})") == {
        "speech": "Ruler on, 10 millimetres, bottom left.", "braille": ["Ruler 10mm", "bottom left"]}
    assert _phrase(f"rulerOnMessage({json.dumps(_shown('0.75', 'in', 'top right', True))})") == {
        "speech": "Ruler on, 0.75 inches, top right. It covers part of the model.",
        "braille": ["Ruler 0.75in", "top right"]}


@needs_node
def test_turning_it_on_says_why_nothing_is_drawn():
    said = {status: _phrase(f"rulerOnMessage({json.dumps({'status': status})})")["speech"]
            for status in ("unit_unknown", "other_layout", "no_room")}
    assert said["unit_unknown"] == "Ruler on, but this model's unit is not known, so no ruler is drawn."
    assert said["other_layout"] == "Ruler on. It is drawn in the Single layout, without the slice graph."
    assert "no room on this display" in said["no_room"]


CHANGES = [
    (_shown(), _shown(), None),
    (_shown(), _shown("5"), {"speech": "Ruler: 5 millimetres.", "braille": "Ruler 5mm"}),
    (_shown(), _shown("0.5", "in"), {"speech": "Ruler: 0.5 inches.", "braille": "Ruler 0.5in"}),
    (_shown(), _shown(corner="top right"), {"speech": "Ruler: top right.", "braille": "Ruler top right"}),
    (_shown(), _shown("5", corner="top right"),
     {"speech": "Ruler: 5 millimetres, top right.", "braille": "Ruler 5mm, top right"}),
    (_shown(), _shown(covers=True),
     {"speech": "Ruler covers part of the model.", "braille": "Ruler covers model"}),
    (_shown(), _shown("5", covers=True),
     {"speech": "Ruler: 5 millimetres. Covers part of the model.", "braille": "Ruler 5mm"}),
    (_shown(covers=True), _shown(covers=False), None),
    ({"status": "unit_unknown"}, {"status": "unit_unknown"}, None),
    (_shown(), {"status": "unit_unknown"},
     {"speech": "Ruler not drawn: this model's unit is not known.", "braille": "Ruler: unit unknown"}),
    (_shown(), {"status": "other_layout"}, {"speech": "Ruler not drawn in this layout.", "braille": "Ruler: Single only"}),
    (_shown(), {"status": "no_room"},
     {"speech": "Ruler not drawn: no room on this display.", "braille": "Ruler: no room"}),
    ({"status": "other_layout"}, _shown(),
     {"speech": "Ruler: 10 millimetres, bottom left.", "braille": "Ruler 10mm, bottom left"}),
    ({"status": "other_layout"}, {"status": "no_room"},
     {"speech": "Ruler not drawn: no room on this display.", "braille": "Ruler: no room"}),
]


@needs_node
@pytest.mark.parametrize("before, after, expected", CHANGES)
def test_a_later_render_says_only_what_changed(before, after, expected):
    assert _phrase(f"rulerChange({json.dumps(before)}, {json.dumps(after)})") == expected


@needs_node
def test_the_braille_line_keeps_the_message_that_caused_it_first():
    assert _phrase('rulerBrailleLines("40%", "Ruler 5mm")') == ["40%, Ruler 5mm"]
    assert _phrase('rulerBrailleLines("Zoom 40%", "Ruler 5mm")') == ["Zoom 40%, Ruler 5mm"]
    assert _phrase('rulerBrailleLines("Depth 40%, 12.5mm", "Ruler 5mm")') == ["Depth 40%, 12.5mm", "Ruler 5mm"]
    assert _phrase('rulerBrailleLines("", "Ruler 5mm")') == ["Ruler 5mm"]
    assert _phrase('rulerBrailleLines("12345678901234", "Ruler 5mm")') == ["12345678901234", "Ruler 5mm"]


@needs_node
def test_a_ruler_message_never_follows_an_older_ruler_value():
    """Turned on, then given in inches: nothing was said in between, so the line
    before it is the ruler's own old value."""
    assert _phrase('rulerBrailleLines("Ruler 10mm", "Ruler 0.4in")') == ["Ruler 0.4in"]


# --- Q, the checkbox and the render request ------------------------------------------------------


def _switch_case(key: str) -> str:
    js = _js()
    start = js.index(f"case '{key}':")
    return js[start:js.index("break;", start)]


def test_q_turns_the_ruler_on_and_off_in_either_mode_and_is_not_repeated():
    js = _js()
    assert "toggleScaleRuler();" in _switch_case("q")
    assert "'2', '3', 'q', 'e'," in js, "Q is a shortcut the handler accepts"
    keys = js[js.index("const AXIS_MODE_KEYS = {"):]
    assert "'q'" not in keys[:keys.index("};")], "Q belongs to both modes"
    repeat = js[js.index("const repeatableShortcuts = new Set(["):]
    assert "'q'" not in repeat[:repeat.index("]);")], "holding Q must not toggle the ruler over and over"
    assert "viewerState.singleKeyShortcuts && normalizedKey.length === 1" in js, "Q obeys the single-key setting"


def test_the_ruler_starts_off_is_not_saved_and_the_unit_is_saved():
    js = _code_only(_js())
    assert "viewerState.showRuler = false;" in js
    assert "SETTINGS_RULER" not in js
    assert "persistSetting(SETTINGS_UNITS_KEY, viewerState.units === 'in');" in js
    assert "viewerState.units = read(SETTINGS_UNITS_KEY) === '1' ? 'in' : 'mm';" in _function("initializeAxisSettings")


def test_the_renders_ask_for_the_ruler_in_the_tactile_request_only():
    js = _js()
    request = js[js.index("const state = {"):js.index("if (sbPanCmd) {")]
    assert "show_ruler: viewerState.showRuler," in request and "ruler_unit: viewerState.units," in request
    export = _function("fetchExportSourceState")
    assert "ruler" not in export, "at 800 pixels the ladder would pick another value"


def test_the_settings_checkbox_does_what_q_does():
    js = _code_only(_js())
    assert "document.getElementById('settings-ruler')" in js
    assert "if (this.checked !== viewerState.showRuler) toggleScaleRuler();" in js
    html = _html()
    assert re.search(r'<input type="checkbox" id="settings-ruler">', html)
    assert re.search(r'<label class="checkbox-label" for="settings-ruler">', html)


def test_a_units_choice_in_settings_like_the_axis_mode():
    html = _html()
    assert re.search(r'<input type="radio" name="units" id="units-mm" value="mm" checked>', html)
    assert re.search(r'<input type="radio" name="units" id="units-in" value="in">', html)
    assert "Millimetres" in html and "Inches" in html
    assert "settings-units-mm" not in html, "tests/test_axis_mode.py keeps that id out"
    js = _code_only(_js())
    assert "document.querySelectorAll('input[name=\"units\"]')" in js
    set_units = _function("setUnits")
    assert "refreshDepthControls();" in set_units and "refreshStatusBar();" in set_units
    assert "if (viewerState.showRuler) sendStateToServer();" in set_units


def test_the_distance_word_checkbox_no_longer_says_mm_only():
    html = _html()
    label = re.search(r'<label class="checkbox-label" for="settings-distance-unit">(.*?)</label>', html, re.DOTALL)
    assert "mm" not in re.sub(r"<[^>]+>", "", label.group(1))


def test_the_shortcuts_list_has_q_beside_m():
    html = _html()
    assert re.search(r"<li><kbd>Q</kbd> [^<]*ruler", html)
    assert html.index("<kbd>M</kbd> Toggle the origin mark") < html.index("<kbd>Q</kbd>")


# --- Answering the render --------------------------------------------------------------------------


# The viewer's whole ruler section, run as it is with the page around it stubbed:
# press(), a render answering, a dialog, and a clock moved by hand.
PAGE = """
const said = []; let dialog = false, timer = null, onClose = null;
const viewerState = {units: 'mm'}, settingsRulerCheckbox = {checked: false};
let renderStateSerial = 0, serverConnected = true, model = 'mug';
let lastAnnouncedParameterKey = null, lastAnnouncementFirstLine = '';
const document = {querySelector: () => dialog ? {} : null, addEventListener: (_, f) => { onClose = f; }};
const setTimeout = (f) => { timer = f; return 1; }, clearTimeout = () => { timer = null; };
const shownModel = () => model, unitsRadios = () => [], persistSetting = () => {}, SETTINGS_UNITS_KEY = '';
const refreshDepthControls = () => {}, refreshStatusBar = () => {};
// Offline this is the viewer's own send, which returns before it asks for anything.
let previewRequestTimer = null;
const sendStateToServer = () => { if (serverConnected === false) viewerSend(); else renderStateSerial += 1; };
const emit = (how) => (message, options) => {
    said.push([how, message, (options && options.braille) || null]);
    lastAnnouncedParameterKey = null; lastAnnouncementFirstLine = message;
};
const announce = emit('polite'), announceAlert = emit('alert');
const settle = () => { const f = timer; timer = null; if (f) f(); };
const close = () => { dialog = false; onClose(); };
const mm = (v, corner = 'bottom left') => ({status: 'shown', value_text: v, unit: 'mm', corner, covers_model: false});
const inch = (v, corner = 'bottom left') => ({...mm(v, corner), unit: 'in'});
const answer = (ruler, serial = renderStateSerial) => noteRuler({model, ruler}, serial);
viewerState.showRuler = false;
"""


def _play(steps: str):
    js = _js()
    section = js[js.index("const RULER_SETTLE_MS"):js.index("/** The name of the model on display")]
    send = "async " + _source_of("sendStateToServer").replace("sendStateToServer", "viewerSend", 1)
    return _run(f"{PAGE}\n{send}\n{section}\n{steps}", "said")


@needs_node
def test_on_says_the_value_once_the_render_answers_and_off_says_so_at_once():
    assert _play("toggleScaleRuler(); answer(mm('10')); settle(); toggleScaleRuler();") == [
        ["alert", "Ruler on, 10 millimetres, bottom left.", ["Ruler 10mm", "bottom left"]],
        ["alert", "Ruler off.", None],
    ]


@needs_node
def test_a_render_that_is_not_the_newest_says_nothing():
    assert _play("toggleScaleRuler(); sendStateToServer(); answer(mm('10'), 1);") == []
    assert _play("toggleScaleRuler(); const s = renderStateSerial; toggleScaleRuler(); said.length = 0; answer(mm('10'), s);") == []


@needs_node
@pytest.mark.parametrize("waiting", [
    "sendStateToServer();", "model = 'cube';",
    "serverConnected = false; sendStateToServer(); serverConnected = true;",
])
def test_an_old_ruler_is_never_read_as_the_current_one(waiting):
    """"." while a zoom is still rendering, after another model is chosen, or after a
    zoom made while the server was down: the last ruler belongs to another frame."""
    on = "toggleScaleRuler(); answer(mm('50'));"
    assert _play(f"{on} said.length = 0; said.push(currentRuler().value_text);") == ["50"]
    assert _play(f"{on} said.length = 0; {waiting} said.push(currentRuler());") == [None]


@needs_node
def test_where_am_i_reads_the_ruler_only_through_that_check():
    where = _function("announceWhereAmI")
    assert "const ruler = currentRuler();" in where and "lastRuler" not in where


@needs_node
def test_a_burst_of_renders_says_one_change_politely_and_keeps_the_zoom():
    got = _play("""
        toggleScaleRuler(); answer(mm('50')); said.length = 0;
        lastAnnouncementFirstLine = '40%'; lastAnnouncedParameterKey = 'zoom';
        for (const v of ['40', '40', '30']) { sendStateToServer(); answer(mm(v)); }
        settle(); said.push(lastAnnouncedParameterKey);
    """)
    assert got == [["polite", "Ruler: 30 millimetres.", ["40%, Ruler 30mm"]], "zoom"]


@needs_node
def test_a_change_is_not_said_from_a_frame_that_a_newer_one_is_replacing():
    assert _play("""
        toggleScaleRuler(); answer(mm('50')); said.length = 0;
        sendStateToServer(); answer(mm('40')); sendStateToServer(); settle();
        said.push('later'); answer(mm('30')); settle();
    """) == ["later", ["polite", "Ruler: 30 millimetres.", ["Ruler 30mm"]]]


@needs_node
def test_on_and_a_unit_chosen_in_one_visit_to_settings_is_one_whole_message():
    assert _play("""
        dialog = true; toggleScaleRuler(); answer(mm('50')); settle();
        setUnits('in'); answer(inch('2')); settle(); close();
    """) == [["alert", "Ruler on, 2 inches, bottom left.", ["Ruler 2in", "bottom left"]]]


@needs_node
def test_a_unit_changed_and_changed_back_in_settings_says_nothing():
    assert _play("""
        toggleScaleRuler(); answer(mm('50')); said.length = 0;
        dialog = true; setUnits('in'); answer(inch('2')); settle();
        setUnits('mm'); answer(mm('50')); settle(); close();
    """) == []


@needs_node
def test_off_from_settings_is_said_when_it_closes_and_once():
    assert _play("""
        toggleScaleRuler(); answer(mm('50')); said.length = 0;
        dialog = true; toggleScaleRuler(); close(); dialog = true; close();
    """) == [["alert", "Ruler off.", None]]


@needs_node
def test_with_no_server_to_draw_it_on_says_so_once_and_the_value_follows():
    assert _play("""
        serverConnected = false; toggleScaleRuler(); sendStateToServer();
        serverConnected = true; sendStateToServer(); answer(mm('10'));
    """) == [
        ["alert", "Ruler on. It is drawn when the server answers.", None],
        ["alert", "Ruler on, 10 millimetres, bottom left.", ["Ruler 10mm", "bottom left"]],
    ]


@needs_node
def test_a_unit_chosen_in_settings_after_the_server_went_still_says_the_ruler_is_on():
    assert _play("""
        dialog = true; toggleScaleRuler(); answer(mm('50'));
        serverConnected = false; setUnits('in'); setUnits('mm'); close();
        dialog = true; close();
        serverConnected = true; sendStateToServer(); answer(mm('50'));
    """) == [
        ["alert", "Ruler on. It is drawn when the server answers.", None],
        ["alert", "Ruler on, 50 millimetres, bottom left.", ["Ruler 50mm", "bottom left"]],
    ]


def test_every_render_and_failure_reaches_the_ruler():
    js = _js()
    send = _function("sendStateToServer")
    assert 0 < send.index("renderStateSerial += 1;") < send.index("if (serverConnected === false) {")
    assert "rememberSliceExtent(data);\n            noteRuler(data, attemptSerial);" in js
    assert "sayRulerWaitsForServer();" in js[js.index("console.warn('Render request failed:'"):][:300]


def test_the_tutorial_names_q():
    from app import tutorial_lessons as lessons

    assert lessons.KEYS["ruler"]["code"] == "q"
    assert "ruler" in lessons.KEYS["ruler"]["does"]
