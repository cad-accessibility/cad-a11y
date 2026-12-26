# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

#### Security
*   Fixed several ways an anonymous visitor could read files from the server, publish content to other visitors, reach another browser's upload, or take the server down. Update any deployment.
*   `/ingest`, `/ingest-test` and looking a workshop participant up by first name at `/workshop` are removed. A tool that sent models to `/ingest` no longer can.
*   Under `docker-compose.yml` only the shipped models are public. Other files in the models directory are no longer listed.
*   Uploads are deleted after 30 days and are refused once the server's quota is full. Print exports are off unless `CAD_A11Y_PRINT_EXPORT=1`.
*   The braille log no longer records the caller's address or browser.

#### Changed
*   On a first visit to `/` or `/viewer`, a small dialog asks whether to do the tutorial before it starts. Yes starts it as before. No, Escape or closing the dialog turns it off, says so once, and leaves it in the Tutorial button; it is not asked again. It is not asked for `?tutorial=start` or `?tutorial=off`, a run in progress, someone who used the viewer before the tutorial, or on `/demo`, `/workshop`, `?ui=simple` or a study. The usage report's tutorial "loaded" count now counts a first visit only when the person chooses Yes, so it cannot be compared with earlier numbers.
*   Exit tutorial is right after the lesson heading on every step and on the lesson list, instead of last in the row of buttons. The lesson list's second Exit button is gone.
*   A study's CSV export calls the slice columns `slice_axis`, `slice_side` and `slice_percent`, which were `cut_axis`, `cut_side` and `cut_percent`. An analysis script that reads them by name needs the new names; a CSV already exported keeps the old ones. A study database with the old names is renamed on start-up, and a closed study's, which opens read-only, still exports its values under the new names.

## [v1.0.0-alpha.2] - 2026-10-15

### 2026-10-15

Follow-ups to the alpha.

#### Added
*   The keyboard shortcuts dialog lists the buttons of a connected display: a DotPad section while a DotPad is connected, a Monarch section while a Monarch is, and neither with no display connected.
*   The origin mark is in Settings again, as a checkbox beside the axis letters. It does what M does, switching to Outline and saying where the origin is, and M ticks or clears it.

#### Changed
*   With the edge letters off, the view label keeps only the top left corner of the display, 8 by 8 pins with a blank pin round the label, rather than the top seven rows, and the model is drawn everywhere else.
*   The pan arrow, drawn at the edge of the display when the model is out of frame, has a blank pin all round it, so in Side by side it no longer merges with the model in the left panel. Its redesign is #282.

## [v1.0.0-alpha.1] - 2026-10-13

### 2026-10-13

From the alpha review.

#### Changed
*   The axis labels never cover the model. The edge letters and the view label sit in strips of their own along the edges, hard against them, and the model is drawn in the area left, with a blank row or column between it and each strip. On a DotPad, with both labels on, the model has 57 by 36 pins instead of 60 by 40. The view label is in the very corner, where it used to sit three pins in.
*   The tutorial has a heading that always says Tutorial, and under it one that says the lesson and the step, such as "Lesson 8 of 15: X, Y and Z, step 4 of 10", so heading navigation finds it again and says where you are.
*   With a display chosen, the tutorial says where each key is: "dot 4 on the DotPad or Page Up on the computer keyboard", and "0 on the computer keyboard" where only the keyboard has it, so a number key is never taken for a dot. Its own keys, N, B, C and P, are on the computer keyboard, and lesson 1 says so.
*   Before naming any DotPad button by dot, the tutorial says what its six buttons are: LP, F1, F2, F3, F4 and RP, dots 3, 2, 1, 4, 5 and 6, as on a Perkins brailler.
*   Connecting a display: the tutorial says what will happen before it happens, that the browser's list of devices is its own popup that a screen reader may not announce, and how to move through it.
*   The tutorial mentions the axis labels when it introduces the mug and again while moving the slice plane, and on a DotPad points out the depth on the braille text line, in US 8-dot uncontracted computer braille, and how the panning keys scroll a longer message. Before naming dots it says that LP and RP are the panning keys.
*   Zooming in explains that the edges of the display are the frame, not the end of the mug, and panning is something to try, no longer a task to finish.
*   Lesson 8 asks no questions: what they asked is said instead. The Mug detective lesson says its exercises are optional.
*   Lesson 12 says how to choose a model from the list and how to upload one of your own, and the main tutorial ends with a summary of what it taught and where to go next before the extra lessons.
*   A new step in lesson 10 goes through the page's headings and what is under each.

#### Added
*   In a browser that can't connect a display, a dialog says so once, after the welcome dialog and before the tutorial, and again whenever Connect is pressed. The note by Connect stays.
*   The DotPad's braille text line scrolls (#154). A message longer than its 20 cells is shown a page at a time, broken at spaces, and with the cursor off the panning keys, LP and RP, move back and forward through it. Each new message starts on its first page. Where the viewer has a short braille form of a message, such as "Z 31%", that is what the line shows.
*   More DotPad buttons: dots 1 2 and 4 5 move the slice plane 1% shallower or deeper, dots 1 2 3 and 4 5 6 move it to the surface nearest you or the far side, as Home and End do (#280), and braille f fits the slice to the display.
*   In the tutorial, a display button counts as the key it does the work of, so a step that asks for Home also takes dots 1 2 3 on the DotPad, and key help names the new buttons.

#### Removed
*   The "Visual previews" landmark, which was read out before the Export heading. Its headings mark that part of the page now.

## [v1.0.0-alpha] - 2026-10-12

### 2026-10-05

#### Removed
*   `/study` and everything under it are gone (#207). The comparison study's control panel was open on both servers, so anyone who found the address could advance a live session, read the answer key and download a participant's interaction log, and its spreadsheet needed no token at all. The study is closed: its protocol is kept as the record of what its sessions did, the last code that served it is tagged `study-instrument-2026`, and the only thing served for it is its data, behind a token of its own, at `/studies/comparison-2026/control`, until that data is stored and the study is retired. `docs/STUDIES.md` says how.
*   `STUDY_CONTROL_TOKEN` no longer does anything.

#### Added
*   Studies are defined in the repository and run at `/studies/<name>`, with the control panel at `/studies/<name>/control`. Each has a status (draft, open, closed or retired), and a server serves exactly what that status allows. Several can be open at once, each with its own database, logs, participant numbers and join codes. `docs/STUDIES.md` is the guide, and `app/studies/definitions/example.py` is a short study to copy.
*   Each study's control panel needs that study's token. It is typed once into a sign-in form and lasts the working day in that browser, and it is never part of an address, so it ends up in no browser history and no server log. A study without a token is not served.
*   A closed study keeps its control panel's downloads after collection ends, so its data can come off a server without shell access. Its database is only read, never created or changed: a server without it says "This server has no data for this study." rather than handing over an empty one.
*   A study's data downloads as one zip: a consistent copy of the database, every session log, the long spreadsheet of completed sessions with a codebook for every column, a second one in the same columns for abandoned sessions and for those a closed study left running, a table of sessions, a report of known data problems, and a checksum for every file. `python -m app.studies export` makes the same zip from a server or a restored backup, and `scripts/download_study_data.sh` downloads it.
*   The data checks look for the problems the review of the study code found (#183), sessions ended twice and participant numbers issued with no session, and also for sessions still running, sessions with no recorded end, rows recorded after the end, logs that disagree with the database, steps whose object never reached the display, and sessions an export could not read. They also name the sessions recorded before the orientation fix (#185), whose depths in the front, back and bottom views read the other way round, and the codebook and README in the zip say so when there are any.
*   Every session records the version of the app and a fingerprint of the protocol it ran, prompts included, so sessions from either side of a change can be told apart from the data.
*   Latin square and balanced Latin square helpers for a study's counterbalancing.
*   The example study, whose panel token is published, runs only where `CAD_A11Y_ALLOW_EXAMPLE_STUDY=1` is set beside `CAD_A11Y_OPEN_STUDIES=example`. `docker-compose.yml` never passes it; `docker-compose.example-study.yml` does, for CI and development.

#### Changed
*   Ending a session before its last step records it as not finished (abandoned): its task set stays available, and its rows are kept apart from the completed sessions'. End used to record every session as completed, even one stopped at step 3 of 22, which counted its task set as run. The panel says which it will be before it asks.

#### Fixed
*   Closing idle sessions could end a session an experimenter had just ended, adding a second end to its record and changing it from completed to abandoned. A session now ends once, and ending it again says so (#183).
*   A refused request to start a session could still issue a participant number, leaving a number with no session and moving everyone after it one place along the rotation. It now issues nothing (#183).
*   A render could be recorded against any running session by naming its number, which counts up from 1. Renders are now matched to a session by its join code.
*   A double click on Next, a held N key, or a second panel on the same session could each skip a step the participant never reached. A step press now counts once, and one made against a step the session has already left is refused. The same holds for the participant's own keys in a one-device session.
*   N and B opened the current step's script before the step had changed, so a screen reader could read the old step out as the new one. The script opens once the move has happened.
*   B in a one-device session said nothing when there was nowhere to go back to. It says so now.
*   A step whose model is missing left the previous object on the participant's display, under text telling them to explore it. The page now says the object is not available and asks them to tell the experimenter.
*   A participant code typed for a new participant could match one the server would give out later, and every enrolment after that failed. The automatic code steps aside now (P02b), and a refused start says why in plain words.
*   Elapsed times in the study data were a millisecond short about once in every 150 values, and a row written while the step changed could carry an earlier time than the row before it.

*   On a Mac, the server aborted as it stopped ("Python quit unexpectedly"), and so did anything else that loaded the renderer, because of the order two mesh libraries load in. It exits cleanly now, and the test of what a demo station serves passes there.

#### Security
*   Spreadsheet downloads put a quote in front of any cell a spreadsheet would run as a formula.

### 2026-10-01

#### Fixed
*   A model whose file extension is in capitals, such as `MUG.STL`, opens. It used to be accepted and saved, and then never found, so the viewer announced the upload and showed the default model instead without saying so. Several CAD tools export `.STL` in capitals by default.
*   The viewer no longer shows a different model from the one you chose. A model that can't be shown, because it has gone or can't be opened, is refused: the viewer says it isn't available and stays on the model you were exploring. It used to show the default model instead, and announce the one you chose as loaded.
*   The model list keeps up. When a model is uploaded or removed, in this window or another, every open viewer updates its list straight away instead of up to five seconds later. If the model on the display is removed, the viewer says so, and says which model it shows instead.

### 2026-09-29

#### Added
*   A tutorial that starts by itself the first time someone opens the viewer in a browser, after the consent dialog, so people who arrive without a facilitator can learn the viewer on their own. It teaches the viewer on a practice mug in 12 lessons: connecting and testing a display, what a slice is, moving the slice plane, render modes, zoom and moving the model, X, Y and Z, Reset and Fit, help and Settings, a set of "mug detective" challenges, and loading your own model. Three extras follow for anyone who wants them: layouts and the slice graph, the cube, and the slider. It runs in a region at the top of the page with the real controls, not in a dialog, so every key works while it teaches them. Each step moves on when the viewer shows you did the thing (the slice plane reached the handle, the render mode came back to Cut), says what changed, and never moves on or repeats itself on a timer. A step with something to read or feel waits for Next (N) instead, and ends with "Press Next (N) when ready." Hints come only when asked for, and on a step that moves the slice plane, Show me (P) does it for you and says what is there. The display chosen in the first lesson becomes the Output device setting and is kept for later visits, and before the end the tutorial links to the guides for building the cube and the slider.
*   Exit tutorial on every step. It pauses the tutorial rather than dismissing it: the viewer is yours straight away, and the new Tutorial button in the main menu, or the top of the keyboard shortcuts list, resumes at the same lesson and step, starts over, or opens any lesson from a list with its status. Closing the tab partway through the first run picks up at the same place next time. Someone who has used the viewer before hears once that the tutorial is there, and it does not start by itself for them. It never starts by itself on the demo, workshop or study pages; the demo offers it from the Tutorial button, and `?tutorial=start` opens it anywhere it is offered.
*   Key help mode, from the tutorial or the shortcuts list: every key and every Monarch or DotPad button says what it does and does nothing, the way VoiceOver's keyboard help and NVDA's input help work.
*   A practice mug in millimetres, standing on Z = 0 with its handle toward negative Y as an OpenSCAD model would, and printable files for it, ten slice plaques and a separate, larger set of mug pieces cut along X at `/tutorial/prints.zip`.

#### Removed
*   P, "Print current render", from the keys and the keyboard shortcuts help. It never worked: the render it was sent with failed, and nothing was printed or saved. #49 has the fix for the server's print path, if printing comes back.

#### Fixed
*   F said the output device's internal name ("View fitted to monarch_hid") and fitted the slice to the Monarch's size on every display. It now fits to the display the render is actually drawn for, and says "View fitted to the Monarch" or "the DotPad" when one is connected, otherwise "View fitted to the display".
*   The README described a LEGO practice round the study no longer runs, a demo chooser that offered every model, and a study panel that started a session as soon as it opened. It now says what each one does.
*   Focus went to the page title twice on every load, the second time a moment after the page was ready, which would pull it off anything focused in between, such as the tutorial's first lesson. The second move now happens only when the page comes back from the browser's cache, which is what it was for.

### 2026-09-28

#### Fixed
*   Uploaded models are private to the browser that uploaded them. The server used to list every upload to anyone who asked, with its location on the server, and would render or export any of them by name. Only the viewer hid them, and it showed the whole list until it knew which models were built in. The server now lists the built-in models and your own uploads, and a request for somebody else's upload is refused, exactly as a name that does not exist is. Closing or reloading a tab, or deleting an upload, now also forgets who owned it, so the next upload of the same name belongs to whoever sent it; the record of ownership used to outlive the file.
*   An email address no longer gives access to anything. Typing somebody else's address in the welcome dialog used to list their uploads and let you delete them, and opening the workshop page with that address handed over their session. The address is now kept only to send project updates, in a file of its own with nothing that ties it to a browser or to what anyone did in the viewer, and the welcome dialog says that rather than calling the usage analytics anonymous. Addresses given before this move to that file the first time the server starts, and the usage database is rebuilt so that no copy of them is left in it. Backups of the usage database taken before then still pair those addresses with sessions.
*   The welcome dialog takes an email address in any script, such as josé@example.es, and refuses with a reason anything that is not one: more than 254 characters, markup, control characters, doubled dots. It used to accept any text without a space, of any length.
*   A failed delete is said aloud as well as shown.
*   On start, the server forgets ownership of uploads whose files are gone, and removes uploaded files that nobody owns. Those are uploads made without saving a cookie, which belong to their tab only until the server restarts; after that nobody could see or delete them.
*   The site's address is the viewer. It used to show a raw list of the server's internal addresses, which a screen reader read out one line at a time, and which named parts of the app that are not meant to be public. `/viewer` still works, with or without a trailing slash. On a demo station the address opens the demo page, which records nothing.

#### Added
*   The viewer says, before you connect a display, to use a screen reader in focus mode (NVDA) or forms mode (JAWS). It is read with the Connect button until Connect has had focus once, and stays on the page after that. Where a braille display cannot be connected at all, it says why: an address that is not https or localhost, or a browser without Web HID or Web Bluetooth, which Chrome and Edge have.
*   The integration API has an address, `/api/v1`, and a public description at `/api/v1/openapi.json`. There is nothing in it yet; it is where tools that send models in will connect. Every error under it is answered in the same JSON shape. A demo station does not offer it.

#### Changed
*   Giving the same email on another browser or device no longer brings your uploads with it. That link is what made the address a key, and it stays gone until there is a sign-in that proves an address is yours.

### 2026-09-22

#### Fixed
*   Pitch and yaw now turn the way the keys say from every view. They used to run backwards from the viewer's starting view and from two others: pitching up showed the object's top rather than its underside, and yawing left brought the wrong side round. The turns are now centred on the person reading the display: pitch up swings the part nearest you up to the top edge, yaw left swings it to your left, and that holds whichever way the object is currently facing (#185).
*   All six views are now the views OpenSCAD shows under the same names. Front, back and bottom used to be sliced from the far side, so 0% depth there was the surface furthest from you, and bottom showed the top of the object turned half round instead of the view from below. 0% is now the surface nearest you in every view, which is what the help has always said.
*   The view is named the way OpenSCAD names it (Top, Front, Right and so on) in the status bar and wherever it is announced, instead of internal codes like "x+", two of which pointed the opposite way to what they suggested.
*   Fitting the current slice to the display (F) centres and sizes the slice again. It measured a different slice once the object had been turned, and even unturned it worked out the zoom against the wrong window, so the slice came out off-centre or the wrong size (#173).
*   The arrows, Page Up and Down, Home and End now work as usual in a focused list, radio group or slider, where they used to move the slice instead. Screen reader users rely on them to move within a control, and had no way to get them back.
*   "." and the status bar name the model on display. After /ingest opened a model in a viewer that was already open, both went on naming the model before it.
*   The help text for the arrow keys said Up goes shallower and Down deeper. It is the other way round, and the help now says so.
*   At 100% depth, Filled, Outline and X-Ray drew the whole model instead of what is left at the far side: a slice that left nothing behind fell back to the unsliced model. They now draw the object's last slice there, the same picture as 99%. Cut mode, which already drew the faces lying on the far side, is unchanged (#252).
*   Renders driven by the cube or the slider were recorded as keyboard renders. The two modules set a variable the viewer never read, so every cube and slider render in the study data so far says `keyboard`. They now say `witmotion` and `slider`. Earlier rows cannot be corrected from the data; anyone analysing input source should know the old ones are wrong.
*   On the study page, P printed and also stepped back. B is the key for back and P is print, as the help says.
*   The depth slider moved the number but not the plane, so turning the model afterwards jumped back to wherever the plane had been, and what it read out to a screen reader never changed from "50 percent depth". Both follow the slider now.
*   Running the test suite no longer leaves files in the repo's `data/` folder. Every run left its one-triangle test models in `data/models` and `data/uploads` (about 2,400 so far on one development machine), and the ones in `data/models` were listed to everyone as built-in models. Runs also left slice caches and lines in the local braille log and usage database. The suite now points the app at a temporary folder that is removed when it finishes. `CAD_A11Y_MODEL_DIR` is new for this: it moves the built-in model folder the way `UPLOAD_MODEL_DIR` moves uploads.

#### Added
*   An XYZ axis mode, now the default, for people who model in OpenSCAD and already think in axes (#185). X, Y and Z slice along that axis, and the same letter again from the other side, so the other side is two presses of one key and every view is one of OpenSCAD's standard views. Each press says the axis, the side you look from as plus or minus, and where the other two axes increase ("X from plus, Y right, Z up"), and the buttons X plus to Z minus do the same with a pointer. Depth works and reads exactly as in Turn mode, in percent from the surface nearest you, for the Arrow, Page, Home and End keys, the slider, the Trinkey and the DotPad's and the Monarch's depth keys (#263). The viewer writes a short braille line for the DotPad's text display alongside the speech. Turn mode is still in Settings, and the study keeps it. No key does something in both modes: a key from the other one only says which mode it belongs to.
*  Settings can turn on and off axis labels at the positive extent of each on-screen axis, and a view info box that includes labels for the other two axes using extreme shorthand: 1 dot for x, 2 for y, and 3 for z, on the side that axis increases toward. Axis labels are computer braille.
*   The view info box names the axis coming out of the display with one cell of computer braille and a + or -. It used to draw a lowercase letter and a plus or minus sign, which pilot participants could not read: a lone lowercase x is the word "it" in contracted braille, and the plus sign read as "ing".
*   "." says where you are in a few words, in both modes: "View from X plus, Y right, Z up. Depth: 50%. Origin: H: 42% V: 42%. Render: Outline. Zoom: 0.0. Model: mug." Turn mode names the view instead ("View from the front"). This is what #193 asked for, and it is correct from every view now that the views are. "," says where the model's origin is on the display, measured from the left and bottom edges ("Horizontal: 42%, Vertical: 42%"), with values past 0 and 100 when it is off the display.
*   M (Mark) toggles the origin on the display (#266). Turning it on switches to Outline and invokes ","; turning it off goes back to the render mode that was showing, unless R has been used to change render mode. The mark is a plus of five pins where the origin is; a T on the edge it lies beyond, its stem reaching that edge, level with the origin; or a square of four pins in the corner it lies beyond. It replaces the origin-marker checkbox in Settings and the hollow square: the mark starts off, in both modes.
*   Single-key shortcuts can be switched off in Settings, for anyone whose screen reader or speech input sends letters the viewer would otherwise act on (WCAG 2.1.4). The arrow, Page, Home and End keys keep working.
*   The study data records the axis mode and where the slice was on every row: the axis, the side it was seen from, and how far along the object. `docs/STUDY_DATA_EXPORT.md` describes the new columns.

#### Changed
*   Reset is now 0, not Z, in both modes, since Z slices along Z in XYZ mode. Pressing Z in Turn mode says where reset went.
*   The cube only changes the view once a face is clearly up and has stayed up for a moment. Held near a corner, it used to flicker between two views, redrawing and interrupting with an announcement each time.
*   Study data: in the front, back and bottom views the same slice now reads as 100 minus the depth it used to (30% becomes 70%), and the orientation recorded for those views changed with it. `docs/STUDY_DATA_EXPORT.md` explains how to tell sessions from before and after this apart in the data itself.

### 2026-08-19

#### Added
*   The study spreadsheet now says which key was pressed, not just that a key was pressed. Counting how often people rotated, changed the rendering, or read their position back is now a matter of counting a column, where before it had to be guessed at by looking for changes in what was on the display between one drawing and the next. The viewer has always recorded this, so it fills in for the sessions that have already been run.
*   A held-down key is marked as such, so a key held to move continuously is not counted as a person pressing it fifty times.

#### Changed
*   Rendering modes are written out in one consistent spelling. Three of them used to come out with a capital letter and one without, which meant a spreadsheet grouping on that column could count the same mode twice. Anything reading the old spellings will need updating, and the two names that were used before a rename now come out as the modes they became.
*   X-Ray is reported as the fourth rendering mode it is, rather than being folded into one of the other three. The study script teaches three, but pressing R cycles through four, so a participant can be in X-Ray without having been told about it. It is left as its own value so that the choice of what to do about it is made in the open rather than settled inside the export.

### 2026-08-17

#### Added
*   Study logs can now be downloaded as a single spreadsheet, covering every session that has been completed, at `/study/export/long.csv`. It is an ordinary address that can be opened in a browser, with nothing to find or paste first. It is one row per interaction rather than one per session, with the time, the phase of the study, the model, the render mode and the orientation on each row, so counting how much of a task was spent in each render mode is a matter of sorting a column rather than writing a program. It is one request, so it can be run again unchanged each time another participant is added.
*   The download covers completed sessions only. A session still running is being written to as it is read, so the file would differ every time it was asked for, and a session that was abandoned stopped partway with nothing recording why. Asking for one of those by name says which of the two it is rather than returning an empty file, so that a participant is never quietly missing from the analysis.
*   That address asks for no token, on a deployment that requires one everywhere else in the panel. Worth knowing what that means: anyone who can reach the server and knows the address can download the interaction data of every completed session. That data is keys pressed, what reached the display, and timings, recorded under participant codes. Names, anything a participant said, and the questionnaire answers are not in it, because the application does not store them anywhere.
*   Orientation, which the viewer keeps as the directions it is looking along, is written out as a rotation in degrees about each of the three axes. The original directions are kept in a column of their own, so the one case where angles are ambiguous, an object pitched to straight up or straight down, can still be read exactly.

### 2026-08-11

#### Fixed
*   Sessions now close when the experimenter reaches the end of them. "Next" on the final step used to do nothing at all, which left the only way to close a session as a separate "End" button that the last step asks you to remember. On the two deployed servers, twelve of fourteen sessions were still sitting open, one of them nineteen steps into a twenty-two step protocol. "Next" on the last step now reads "Finish session" and closes the record, after asking first.
*   Sessions that were started and walked away from no longer claim to be in progress forever. A session with no activity for twelve hours is marked as abandoned, which is what it is. Nothing is deleted: it keeps every interaction it recorded, and it simply stops being offered to the next experimenter as a session running on that set of models. The wait can be changed with `STUDY_SESSION_IDLE_HOURS`.
*   An abandoned session is never counted as having used its models. Only a session someone actually finished does, so a run that was cut short leaves its combination free for the next participant rather than quietly dropping it out of the balanced design.

### 2026-08-10

#### Changed
*   The objects in the study have changed. The Lego brick is now one of the objects a participant is asked to explore and compare, rather than the warm-up it used to be, and the coat rack has been taken out. The three objects are now the Lego brick, the pencil holder and the cane tip, and each participant still gets two of them. The coat rack's models still ship with the app; they are simply not part of a session any more.
*   The experimenter now chooses which two objects a participant gets, instead of the panel deciding. Opening the control panel lists all six combinations, and picking one starts the session on it. This is the only thing the panel asks for before a session begins.
*   Combinations that have already been run are struck through in that list, and each one says in words that it has been run, so the list is as clear read aloud as it is on screen. It also says when a session is running on a combination right now, which is what stops two experimenters starting on the same one at the same time.
*   Once every combination has been run, the list comes back with all six available again as a new round. Nothing has to be reset, and nobody has to keep count: the list is worked out from the sessions that have actually been completed. A session that was started and then abandoned does not use up its combination, and a combination deliberately run twice is shown as run twice rather than quietly evened out.
*   A combination that has already been run can still be picked. It is marked, not blocked, so an experimenter can deviate when they have to, for a missing print or a participant who has seen one of the objects before.
*   Starting a session on an object the study no longer has is now refused outright. It used to be accepted with the unknown object silently dropped, which produced a session one task short, and the only sign of it was a second task that put nothing on the display.

## [v0.3.0] - 2026-08-09

### 2026-08-07

#### Added
*   A new `/study` page runs a study session from beginning to end. It is the same viewer participants are onboarded on, with the model list taken away and a small study area added at the top: the current step, how far through the session they are, and an "I am ready to move on" button. Models load themselves at each step, so nobody has to find one in a list while a participant waits.
*   An experimenter control panel at `/study/control` shows what to read aloud at each step, which printed model to hand over, and what actually differs between the two versions of the current object. Moving to the next step moves the participant's page and loads the next model onto their braille display. The two pages stay in step across two machines, so the experimenter can run the session from their own laptop.
*   Each run records the participant under a new participant ID, and every interaction with the application is recorded against it: which keys were pressed, what reached the braille display, what the screen reader was told, when each step began, and how long everything took. This goes to its own database, kept apart from the usage database so that ordinary maintenance can never reach a session that has already been run.
*   Alongside the database, each session is written to its own log file, one line per event, each line carrying the full state of the viewer at that moment. It is written independently of the database, so a session can still be reconstructed if the database write is the thing that failed.
*   The control panel says whether recording is actually working while the session is running. Previously the only way to find out that data had not been captured would have been to look for it afterwards.
*   Each participant explores a practice Lego brick, then two of the three model pairs. Which two, and in which order, follows a fixed balanced design rather than being drawn at random, which at this number of participants would routinely produce a lopsided set. The panel shows the whole assignment table, so it is clear in advance which objects to have printed and ready.
*   Every model loads into the same starting state: the object upright, sliced through the middle, zoomed out and centred. The second version of an object therefore starts exactly where the first did, so what a participant notices is a difference between the models rather than between viewpoints.
*   Session data can be downloaded from the control panel as a single file, so analysis does not begin with getting a database off the server.
*   Running a session is now: open the panel, read two things out. Opening `/study/control` starts a session straight away — there is no form to fill in first, because the participant number, the model pairs and the session number are all decided by the protocol. The panel then shows the address for the participant to open and a four-character code for them to enter, and that is the whole setup.
*   The panel no longer needs a secret. It used to be reachable only with a token that had to be found in the server's own log, which was the most confusing part of running a session. Anyone who can reach the address can now open it. A deployment that wants the old behaviour can still require a token by setting one.
*   The code the participant enters is asked for every time, whether one session is running or several, so there is a single instruction to give rather than one that changes with circumstances. It avoids letters and numbers that sound or look alike, since it is usually read out to someone who cannot see the screen.
*   Each browser tab of the panel runs one session, so two people can each open the panel and run a participant at the same time without affecting each other.
*   Sessions can be run with only one computer. "Run the study on this device" hands the window over to the participant, and from then on the session moves to the next step when they say they are ready, instead of waiting for a control the experimenter can no longer reach without taking the screen reader away from them. What the participant sees is the ordinary participant view, unchanged, and the session is recorded exactly as it would be on two machines. Keep the protocol to hand, as the script is not shown on that page.

*   Each step tells the experimenter what to do, what to say, and what to ask, labelled separately rather than run together as one block of text to interpret mid-session. Spoken lines are shown in quotes; actions and reminders are not.
*   The background questions, the rating scale after each object, and the closing discussion questions are all in the panel to be read from, so there is no second document to keep open. They are asked out loud and the answers are written on the experimenter's own sheet: the panel offers nowhere to type them and records none of them.

*   Two experimenters can now run participants at the same time on the same server. Sessions are independent: each keeps its own place in the protocol, loads its own models, writes its own log, and drives only its own participant's page. The panel says when another session is already running, and warns if more than one participant view is connected to yours, since that would record every interaction twice.

The participant is never shown the model's name, since a name like "2x4 brick" answers the question they are being asked to work out by touch. Consent is not part of the session: it is given beforehand, so the first step is about settling the participant in and the second about setting up the machine and the display.

### 2026-07-28

#### Fixed
*   The model list no longer empties itself. It appeared fully populated, then collapsed to "No models found" and became unselectable a moment after the page settled, leaving no way to choose a model. It now stays populated and usable.
*   The models that ship with the app are the ones you actually get. A Docker deployment was serving a different set from the one in the project, so familiar models such as the mug, cane tip, rocking chair and lego bricks were missing.
*   A model you add to the project now reaches a server that has been running for a while. Previously new models only ever appeared on a freshly created deployment.

#### Changed
*   Models you upload are now kept separately from the ones that ship with the app, which is what makes it possible to show them only to you. Uploads previously shared a directory with the built-in models, so the app could not tell the two apart.
*   An upload named after a built-in model is stored under a slightly different name instead of shadowing it, so both stay reachable.
*   Added a maintenance script that reports, and on request removes, files left in the built-in model directory by earlier versions. See the README section on where models are stored.
*   A deploy that does not come up now fails instead of reporting success. The pipeline finished as soon as the container was created, so a site returning an error looked like a healthy release and was found by a person rather than by the deploy.
*   The deployment guide now covers where data is stored, how to back it up and restore it, and what to check when the site is unreachable.
*   Added a script that checks a running server against the problems that have actually caused outages here, so the state of a deployment can be confirmed rather than assumed.

### 2026-07-23

#### Changed
*   The simplified workshop viewer now offers the Zoom controls, so a participant can zoom in on part of a model and feel its detail on the braille display.
*   The simplified workshop viewer no longer shows the output-device chooser. The braille display connected at the station already receives the model, so the choice was redundant and could be set wrong.
*   The simplified workshop viewer now opens on the y+ view in X-Ray rendering mode, so a session starts from the orientation and rendering participants work with. The full viewer is unchanged and still opens on x+ in Filled.

### 2026-07-22

#### Changed
*   Uploaded models, the usage database, and render and log output are now stored in Docker-managed volumes rather than in a folder on the server. This makes deployments work without depending on file permissions being configured just so on the university file share, which is what had been breaking them.
*   Because of that move, this data is no longer in its old location on the server and is not covered by whatever backs that location up. `docker compose down -v` now erases uploaded models and the usage database. The deployment guide explains how to back them up and restore them.

### 2026-07-15

#### Added
*   Another tool can now send a 3D model straight into cad-a11y. A new endpoint receives an STL file, together with the participant's first name, and returns a link that opens the model in a workshop-ready viewer.
*   A simplified workshop viewer at `/workshop` shows only the controls that matter during a session: View, Depth, Rendering Mode, the output-device selector, and the Monarch and DotPad connection panels, alongside the tactile preview.
*   Participants open their model by entering their first name on an accessible page. Each participant is given a stable id, so every model they send is saved and their in-app actions are recorded together, while only their most recent model is shown. No email address or account is required.

### 2026-07-13

#### Changed
*   The first-visit consent dialog now decides what is stored *before* anything is saved. No session cookie or record is created until you respond to the dialog, and dismissing it with the Escape key stores nothing at all. Previously a cookie was set the moment the page loaded, before you had made a choice.
*   The consent dialog is clearer about what each choice does. The buttons are now "Allow analytics" and "Don't track me" (previously "Accept & Continue" and "Continue without email", which behaved almost identically when no email was entered), and sharing your email is now independent of the analytics choice.

#### Fixed
*   Entering an invalid email address in the consent dialog now shows an inline error and keeps the dialog open, instead of quietly failing and re-showing the dialog on your next visit.

### 2026-06-29

#### Added
*   Cross-device model access. Providing the same email address on a new browser or device immediately shows all models uploaded in previous sessions — no re-uploading needed.

#### Fixed
*   First-time deployments failed with "unable to open database file" because the database directory was absent from the image. The container now starts cleanly on a fresh deploy.

### 2026-06-28

#### Added
*   Integration tests covering upload persistence, model deletion, and cross-session model access were added to the test suite.

#### Fixed
*   The model dropdown was showing uploads from other active sessions. Now only built-in models and your own uploads are visible.

### 2026-06-27

#### Added
*   Uploaded models reappear in the model dropdown when you return to the viewer. Your uploads are now saved to the database under your session and restored automatically on every subsequent visit.
*   A "Remove uploaded model" button permanently deletes any of your uploads. The model disappears from the dropdown immediately and does not return on future visits.

### 2026-06-26

#### Added
*   An accessible consent dialog appears on first visit. You can optionally provide your email to enable cross-device model access and opt in to usage analytics. Both choices are remembered for future visits.
*   Integration tests covering all session persistence and analytics endpoints were added to the test suite.

### 2026-06-25

#### Added
*   Session data (uploaded models, visit history, consent) is now stored in a SQLite database. Sessions persist across browser restarts and server redeployments.
*   A session cookie is set on first visit and used to associate uploads and preferences with future visits. Five new API endpoints support reading session state, updating identity, managing uploaded models, and recording interaction events.
*   Render analytics are recorded per render call (view, render mode, depth, zoom, layout, input source). Client-side events (section dwell, keyboard shortcuts, device connections) are collected when consent is given.
*   Operators can now set `DATA_DIR` in `.env` to point all persistent data (uploaded models, database, renders, logs) to a network share. Data survives container redeployments without any manual backup step. See `.env.example` for details.

#### Changed
*   The container now runs as UID 48 (apache user) to match the write permissions granted by university NFS servers. Named Docker volumes have been replaced with `DATA_DIR`-driven bind mounts.

### 2026-06-24

#### Fixed
*   Tags pushed to the GitHub repository were silently dropped and never forwarded to the GitLab deployment mirror. Tags are now correctly propagated.

### 2026-06-23

#### Added
*   OSS contribution infrastructure: branch protection rules, pull request template, and issue templates for bugs, accessibility reports, and feature requests.
*   GitHub Actions CI pipeline running lint, type checks, and the full test suite on every pull request.
*   Automated deployment mirror from GitHub to the UW GitLab instance via GitHub Actions.
*   Deployment documentation covering Docker setup, environment variables, and first-run instructions (`docs/DEPLOYMENT.md`).
*   Dependabot for automated dependency updates across pip, conda, and GitHub Actions.
*   Stale issue and pull request automation to keep the backlog manageable.
*   Conventional Commits enforcement on pull request titles via GitHub Actions.
*   Integration test scaffolding using the Flask test client with pytest.

#### Changed
*   Upgraded runtime from Python 3.9 (end-of-life) to Python 3.12.
*   Updated all dependencies unlocked by the Python upgrade: `flask-cors >=5.0.1`, `numpy >=2.5.0`, `requests >=2.34.2`, `bleak >=3.0.2`, `ruff >=0.14.14`, `mamba-org/setup-micromamba v3`, `actions/github-script v9`.

#### Fixed
*   A broken pip install step in the Dockerfile silently swallowed errors for all packages, meaning the container could start without Flask installed. The `|| true` fallback now covers only the optional packages (polyscope).
