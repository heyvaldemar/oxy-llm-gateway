# The page at oxy.dev

One static page. A visitor picks a case and sees what a released Oxy answered: the request, the HTTP status and the audit row it left. The answers are recordings. Nothing on the page talks to a live Oxy.

| Path | What it is |
|---|---|
| `src/` | The page's template, style, two scripts, logo, fonts and response headers |
| `recordings/<tag>/` | What release `<tag>` answered, and two pictures of its dashboard |
| `stills/<tag>/` | The picture of the page that goes with a link to it |
| `recorder/` | The scripts that made those files |
| `logo/` | The script that draws the logo |
| `build.py` | Puts the page together into `dist/`. Python 3.11 or newer, standard library only |
| `tests/` | `test_site.py` checks the built page against its sources, `browser.py` uses it in Chromium |

## Build and look at it

```bash
python3 site/build.py
```

```bash
python3 site/tests/browser.py serve 4180
```

The page is then at <http://localhost:4180>. The second command also listens on the local network, so stop it when you are done.

The build takes the proof numbers from [`status.json`](https://github.com/heyvaldemar/oxy-llm-gateway/blob/status/status.json) on the `status` branch, and everything about the demo from the newest folder in `recordings/`. It stops, and leaves no page, when:

- `status.json` is missing, or a field that the page uses is absent;
- a proof in it does not hold, or its latest run is not the run that the proofs come from;
- a time in a source does not say by which clock it was written. The page writes every time in UTC;
- the recordings of a release were not all made on the same commit;
- `models.json`, the results of the checks on real models, is there but not complete. While the `status` branch has no such file, the page has no part about real models;
- a recording does not show what its text on the page says;
- the release has no picture for links (see "Record a release");
- a file that would be published has something in it that looks like a key.

`models.json` holds the latest check of Oxy on each real model:

```json
{"models": [{
  "provider": "...", "model": "...", "answered_as": "...",
  "at": "2027-01-02T03:04:05Z", "commit": "...", "run_id": 123, "run_url": "...", "cost_usd": 0.0123,
  "checks": [{"name": "...", "holds": true}]
}]}
```

`model` is the name that was asked for, and `answered_as` is the name that came back with the answer. The page shows both when they differ. `cost_usd` may be `null`, and then the page names no cost. Every other field is needed.

Beside `models` the file can have `board`, the request log of the last run with real models, in the order the requests were sent:

```json
{"board": {
  "at": "2027-01-02T03:04:05Z", "commit": "...", "run_id": 123, "run_url": "...", "budget_usd": 0.02,
  "requests": [{"model": "...", "status": 200, "tokens": 412, "cost_usd": 0.0021}]
}}
```

With `board`, the table "What the AI tried, and what Oxy blocked" is drawn from that run. The list of its single requests names the models, and the table gives the date of the run. Each new run replaces the last one. Without it, the table is drawn from the recording of the release, and says so with the release and the date. A 402 in `board` has to come after the requests that the budget paid for, as in any real log.

A model that has just come out has no checked price yet. Such a model, and each of its requests in `board`, also has `"price": "assumed"`, and the page says "price not confirmed yet" beside it. With a checked price the field is left out.

A status is 200, 402, 410 or 451; the build stops on any other, because the page has no words for it.

The words are in `ANSWERS` in `build.py`: what the AI did, in the list and in the table, and what was at stake when Oxy blocked it. This part and the headline say "AI", because they are for a reader who does not build agents. The technical parts and the parts about regulators say "AI agent", as the API of Oxy and the regulators do.

The page calls a thing by one name: "audit log", never "request log"; "an accepted key", never "a valid key"; "kill switch" for the call that stops a session. A test holds the first two.

One figure on the page is not Oxy's own: the average cost of a data breach, in `BREACH` in `build.py`, with its date and the address of IBM's press release. IBM brings out the report each July. Change all three then; a test holds them together.

## The scene on the first screen

The page is made for a tired reader. The case of the secret comes first: a secret that has left cannot be called back, and a reader takes that case in at a glance. Every case begins with an empty stage and the first request of its recording, and plays it to the last one, so that whatever stands on the two sides has been seen to come there. Until 1 January 2027 a case began in the middle, with what had passed by then already at the provider, and Vladimir asked why it was full of requests when he had just opened the page. In the case of the secret a clean request goes through first, and the second one carries a token: Oxy refuses it with 451 within four seconds. The case of the budget runs the whole loop: the chips stream through, the ring fills up, and after some ten seconds those that no longer fit get their 402. The order of the cases is the order of `SCENARIOS` in `build.py`, and the line under the headline and the four risks follow it. The ring of the logo is the gate they come to. With a refusal the last word of the headline turns red, and the reason stands under the ring (`clause` in `SCENARIOS`; `llms.txt` has the same words). Under "The model provider" stands what it did not get, in the plainest words ("never got a secret", "got nothing after the stop": `kept` in `SCENARIOS`), so that a glance says what Oxy was good for. The prompts themselves are those of the recording, word for word. They read like an agent's work, and each is under 40 characters, so that a request stays on one line on a phone; `recorder/record.py` has them, and the page cannot be given others without a new recording. What the recording cut stays covered in the scene by the recording's own marker, `[cut: …]`, word for word, as in the recorded cases lower on the page. On 1 January 2027 he looked at three dots in its place and chose the marker.

What came of each request stays in sight on the two sides of the ring, so that one glance says what Oxy stopped and what got through (his words of 1 January 2027: let those that do not pass gather on the left, try again and beat against the logo, and let those that passed gather on the right and float there). A request that Oxy refused drifts back from the ring, turns red and stays in front of it. Every few seconds it drifts to the ring again and touches it, a ripple runs out from the ring, and it drifts back once more. That knocking is drawn and not recorded. The page says so under the cases, and nothing counts it. Each refused request is another example: until 1 January 2027 the agent of the recording tried one of them twice and its label said "×2", and he asked for different ones, since all of them knock many times anyway. A request that passed floats in its place at the provider. In the case of the budget each request is a round chip with its number, white or red like the others. Those that passed follow one another like beads on a thread (`chain` and `thread`): the next one moves the others on, and the last of them goes out into the figure of how many had passed before them. Ten are in sight (fewer on a small phone), and with the figure they make the 52. Until 1 January 2027 each of the 52 was a glossy ball; he said they did not look like the rest of the page. Under the name of the agent stands how many were refused (`tally` in `film_of`), and under the provider how many it got.

Nothing in the scene jerks (his words of 1 January 2027: the movement was sharp and a little torn, and so was the change from one case to the next). Every way begins and ends at rest (`glide`, `smooth` and `brake` in `src/live.js`). A request that passes does not stop in the ring: it goes in and comes out at one speed, and comes to rest slowly in its place. The chips of the loop go into their oval in one long bend and keep their speed in every curve. A request fades out as it goes in under the ring and comes up again on the other side, the red of a refusal comes up over the white, and the silk, the gauge of the budget and the turning of the ring follow what happens with a delay and never leap. When another case comes, what stood on the stage drifts off to its own side and fades (`part`), and then the first request of the next case sets out.

In the case of the stop the ring says what a person did: "you stopped the session", and then each refusal says "Refused: you have stopped the session". The name on the left is the agent's from beginning to end. Until 1 January 2027 it turned into "An operator, sent one call" for not quite three seconds, and Vladimir took that for a fault. Only a visitor who presses the button for the stop is called "You, the operator", until the next press.

`arrange` in `src/live.js` gives each request its place before anything moves, so nothing makes way for anything, and no request ever lies on another one, on its way as little as at rest (his words of 1 January 2027: they must not cover each other when they fly). The earlier ones take the places farther off, so a later one never has to pass over them. On a wide stage what was refused stands in rows above and below the way of the next request. A refused one leaves that way first and then moves back, and it knocks along its own row. On a phone the way runs down, so the rows stand over the ring and under it, and the next request comes up right at the ring. What has come to its side stays there until the case is over (his words of the same day: it is odd that the first one came, was refused and then was gone). So the case of the secret has three requests that pass and three that are refused, as many as a phone and a low laptop screen have room for, and the group `stays` of the browser test holds that at eight sizes. A phone held upright gives the scene the height it needs for that, and the button that sends still ends on its first screen from 640 px of height and 360 px of width on. Only a phone with less than about 635 px of height has too little room: there the pile of the refused ones moves up, and the oldest goes out at its top.

A frame has to cost little, or the scene stutters on a slower machine. On 1 January 2027 it did, most of all in the case of the budget: the figure in the middle was written anew in every frame, and each time the browser laid out the whole page again. So `put` writes a style only when it changes, a text is written only when it is another one, and only the requests on the stage are layers of their own. The ring, its gauge and its ripple are layers too, so nothing else is painted again with them. The silk works out along 256 columns what changes only along the way, which leaves each pixel a smaller part, and it has at most 1.2 million pixels. It is drawn some sixty times a second at most, also on a screen that shows twice as many frames, and in every second frame on a machine that is still late. The requests move in every frame. The group `apart` of the browser test checks that no two requests touch and that the page is not laid out again while the scene moves. The requests are parts of the page and not of the silk: they are there without WebGL2, and with reduced motion they stand still at the end of the case. Without JavaScript there is no scene, and the words of each case say the same. `build.py` puts every number, status and prompt into the page for it. What the case is about stands below in a sentence or two, and those words do not move. The request, the answer and the log row stand once on the page, whole, under "The requests, word for word", and each case links to its own. A case stands at its end for seven seconds, and then the next one comes. The three cases follow each other round and round, until the visitor presses Pause or takes a case into their own hands. A case does not leave while the pointer rests on its words or while some of them are selected. A case that the visitor chose stays at its end, and so does one whose words a finger has touched: on a phone that is the only sign of a reader.

The parts of the page stand in the order of a reader's questions: what Oxy is, with the demo; what can go wrong; what was at stake; where Oxy sits; the proofs; what regulators ask; the raw requests, for a reader who wants to see them; who makes it; how to run it. "Run Oxy yourself" is the last part, so that the page ends with what to do next, and "Try it" in the menu leads there from everywhere. The same words, "Run Oxy yourself", lead there from two more places: beside the button, when a visitor has played a case to its end, and under the proofs, where an engineer has seen enough. Under the headline stands one short line: what Oxy is, and what it blocks. Until 1 January 2027 three lines stood there, with every reason of a refusal. The scene shows those reasons, so he had the lines cut, and the scene begins higher. A test keeps it to 75 characters: one line from 640 px up, two on a phone, and three at 320 px. With the cases stands how many planted bugs the proofs caught, as a link to them. The line says "Its tests" only when that run was on the commit of the recorded release, and "Tests on the main branch" otherwise.

Each of the four risks has two paragraphs: what Oxy does, and where that ends. The limits are the repository's own: the check for secrets matches patterns and is a heuristic, the reserve of a budget is an estimate, a stop is for a session and not for the API key. Under "Where Oxy sits" the page also says that the default settings keep the whole answer to some requests in a response cache, and links the privacy modes for which answers and for how long: the page types no such number by hand. Read them against the README of the release at every new recording.

The menu of a phone keeps "Proofs" and "Try it", and "GitHub" where it has room. A link from a risk to its proof marks the row it leads to.

Under the table of the proofs stand four more checks of the same run, a sentence each (`ALSO` in `build.py`), and on how many of the last days the proofs held. When `status.json` names the types of secrets (`proofs.dlp.secret_type_names`, from release 1.1.12 on), the row of that proof lists them. A list that is not as long as the count of types stops the build. The case of the stopped session shows the call that stopped it, word for word. The latest run is nearly always one of `main`, and not of the release that was recorded. So the page also names the release's own run, from `RELEASE_RUNS` in `build.py`. Under the dashboard and in "Run Oxy yourself" stands a letter for a reader who would not run Oxy but knows who would: its subject and its text are `FORWARD`, `ASKS` and `ABOUT` in `build.py`, and it is addressed to nobody.

The button hands the case to the visitor, who is now the agent. In the budget case one press starts the loop: it sends the recorded requests one after another, from the first to the last, and a ring around the logo shows how much of the budget is gone. The next press pauses it. In the other cases each press sends one request, and the call that stops the session is the operator's. The ring turns red only with a refusal. Nothing leaves the browser. The keyboard sends as well, and with reduced motion each answer is there at once. The words on the button are in `SCENARIOS` in `build.py`: `invite` before the first press, and `acts` after it, by the kind of the next request.

The words, the requests and the ring are ordinary parts of the page, so they are as sharp as any text. Only the silk behind them is drawn with WebGL2, finer than the pixels of CSS where the screen is. The browser prepares it beside the page, so the words and the buttons work before it appears. It parts under the pointer, swells around a request, and a refusal runs back through it as a wave. A machine that cannot keep up gets a silk that stands still, never a coarse one. Without WebGL2 the scene plays without the silk. Without JavaScript the three cases stand one under the other, complete. With reduced motion the scene stands at the end of its case, with both sides filled, until the visitor presses a button. The silk warms up only between the agent and the ring. Past the ring it goes out when nothing gets through any more, as after a stop or with a spent budget, and it stays when clean requests still pass. It also stops when it is out of sight.

Everything on the page stands on one axis, in the middle, in one column of at most 64rem. Lines hold up to about 75 characters, and a text in the middle has at most four of them on a wide screen. The sizes of text are few: 0.875rem for code, 0.9375rem for notes and labels, 1.0625rem for reading, 1.25rem for what leads into a part, and above that only headings and figures. `src/style.css` names them at its top, with the colours, the two radii and the three shadows. On a phone the parts below the scene read from the left edge, and a low screen gets a lower scene, so that the button stays in sight. The menu, the row of the cases and the table of the proofs ask for their own width in letters and not for the width of the window, so a reader who makes the text twice as large gets the narrow form and loses nothing. In the table of the proofs, those that came to the same figure share one large figure. The ring below the table is a chart: it has one pearl for each bug that was planted in Oxy, in colour when the proofs caught it and hollow when they did not, and `build.py` draws it from `status.json` (`barbs_svg`). Under each pearl lies a petal of thin silk. The petals let the colours of some eight neighbours through, which makes the silk of the logo. All petals are drawn first and their white edges on top of them, so none is the first or the last, and the ring has no beginning. The more bugs there are, the thinner a petal is, so that the silk keeps its depth. A test holds all this for today's count, for 69 and for 120.

The page is for a reader in a hurry, and what only an engineer needs is one click away (his words of 1 January 2027: a tired manager must not drown in it). So each part shows a heading, a sentence and one thing to look at. The three raw requests and answers are folded under their status codes, and one opens at a time. How Oxy reserves a budget, fails and starts, the four other checks of the proof run, the measures of the guidance and the single requests of the table are folded too. A test sees to it that none of them is open from the start.

`src/page.js` does the rest. It marks the current part in the menu. It compares the date of the proof run with the visitor's clock, and when the run is older than two days the page says so beside the date (14 days for a check on a real model). It copies the commands of the part "Run Oxy yourself" at a press, and it opens the audit log of a case at the first request that Oxy refused. A link to a recorded case opens that case.

The table "What the AI tried, and what Oxy blocked" is the one thing on the page that says all of what Oxy is for. It has a row for what passed, with the budget that paid for it, and a row for each thing Oxy blocks: a secret, a spent budget, a stopped session. Each has one large figure and the loss that Oxy kept away. Under the rows stands the audit log, a mark for each request in the order they came. The marks of the blocked ones are taller, so that colour is not all that tells them. Until 1 January 2027 a list of single requests ran here without end, with the word "Blocked" in four places at once; he called it untidy and ugly. `build.py` writes the table into the page complete (`board_html`). `page.js` counts the requests up once, in their order, when the table comes into sight, and lights the row that each belongs to. That takes under five seconds, so it needs no button that stops it. Then the table stands, and a pointer on a mark shows its row. Without JavaScript, with reduced motion and on paper it simply stands. The single requests, with their tokens and costs, fold away under it. The source of the breach figure never does. The pictures of Oxy's own dashboard open from the links below it, over the page, where they can be zoomed and dragged. Without JavaScript the same links open the picture files.

`dashboard.json` has each request's answer, and the tokens and the cost of its audit row. The build stops when the costs do not add up to the recorded budget. The dashboard's project may spend $50, and each request it pays for carries a large context to a large model (`BUDGET`, `MODEL`, `INPUT` and `OUTPUT` in `recorder/camera.py`).

The page has one light colour scheme. Cool colours are requests on their way, and warm colours are a refusal. The logo has both. It is a feather bent into an O, after the feather of Maat: in the Egyptian Book of the Dead a heart is weighed against it, and the weighing decides who may pass. `logo/draw.py` draws it from a formula, in any size. `src/mark.webp` is the ring of the scene. It also stands in the plate of Oxy in the part "Where Oxy sits", and at the end of the page, beside the words that say what it means.

"Where Oxy sits" stands still: three plates and the way between them. Until 1 January 2027 the silk and the ring of the first screen moved there a second time, with requests of their own, two counts and a button to hold them. He asked whether they belong there and whether they repeat the first screen. They did, so they are gone, and `live.js` draws one silk.

Links to other sites open in a new tab, so the page stays open behind them, and a screen reader says so. `outward` in `build.py` marks them, so a new link needs nothing of its own. Links inside the page stay in its tab.

What moves by itself for more than five seconds has to have a way to stop it (WCAG 2.2.2). That is the scene of the first screen alone. It has one small round button beside the cases, with a sign and no word, as large as a finger needs and named for a screen reader. Everything else moves once and for less than five seconds, or only while a pointer is on it. A test looks for anything that does not keep to that.

Three more things answer a pointer and move only then, or once. The silk of the ring of planted bugs opens under a pointer, just where the pointer is: every point of a petal, of its edge and of a pearl slides round the middle of the ring by how near it is, so the petals bend, and they swing back when the pointer has gone. The mark at the end of the page tips like the pan of a scale and comes to rest when it comes into sight, once and in under three seconds, and after that it leans to a pointer. Each portrait of a maker stands in a ring of the logo's colours and in their light. When the portraits come into sight, the colours and a glint go round once, in under five seconds, and they go round again for as long as a pointer rests on the card. The colours run there and back, from light blue over blue, violet and pink to coral and home the same way, so each stands beside its neighbour and no two ends meet in a seam. They are `RIBBON` in `build.py` for the ring of planted bugs and `--ribbon` in `src/style.css` for the light, and a test keeps the two alike. All five were read from the logo's own pictures, `src/mark.webp` and `src/icon.png`. The style sheet's own blue, violet and red at its top are darker, because text is set in them. Without the script, without WebGL2 or with reduced motion the still stands there. Below the scene each part settles into its place like a feather when it comes into sight: it fades in and sinks by a line's height in a little over a second, once, and parts that come together follow one after the other. `page.js` does it in its own time. Until 1 January 2027 it was tied to the scroll, and with a mouse wheel it came up in jumps, one with each notch. What is on the screen when the page opens, and what a jump has passed over, is simply there, and so is everything without the script, on paper and with reduced motion. `src/icon.png` is for the menu and the browser's tab, and `src/icon-180.png` is for the home screen of a phone. The fonts, Archivo and JetBrains Mono, are in `src/fonts/` with their licences (SIL Open Font License). Both are cut down to what the page uses: Archivo to the weights 400 to 600 and the widths 100 to 108, JetBrains Mono to the weights 400 to 600. Together they weigh 73 KB, and 142 KB as they are downloaded. The letters are the same, and no point of an outline moved by more than a thousandth of the font's size. `src/style.css` names the same ranges, and a test stops a style that asks for a weight or a width outside them. A new download of a font is cut the same way with fontTools (`pip install "fonttools[woff]"`), which neither the build nor the tests need:

```bash
fonttools varLib.instancer archivo.woff2 wght=400:600 wdth=100:108 -o site/src/fonts/archivo.woff2
```

```bash
fonttools varLib.instancer jetbrains-mono.woff2 wght=400:600 -o site/src/fonts/jetbrains-mono.woff2
```

## For search engines and assistants

`TITLE`, `ABOUT` and `SHARED` in `build.py` are the title, the description and the words under the picture of a link. They name the kind of thing Oxy is in the words people search for: open-source, self-hosted, LLM gateway, AI agents. The same words stand in the text of the page, and a test holds both.

The build also writes three small files:

- the data for search engines inside the page: the site and its name, the code, and the two makers. Each maker has the name that their own site gives them in its data, so that the three sites speak of the same person. It names no price and no rating, because Oxy has no reviews to show stars for;
- `sitemap.xml`, with the day of the last proof run or of the recording, whichever is later;
- `llms.txt`, for an AI assistant that is asked about Oxy or told to set it up: what Oxy is, which providers it talks to, the HTTP status of each refusal, the commands that start the recorded release, who makes it, where the evidence and the limits are. The page and `llms.txt` also say the other names of such software, "AI gateway" and "LLM proxy", once each, because people search for them.

The picture that goes with a link stands at `stills/<tag>/`, as it does here. The services that show links keep a picture by its address, so the one of a new release has an address of its own.

`src/_redirects` answers `/favicon.ico` with the icon of the page, for the services that ask for that address without reading the page.

The raw requests, answers and logs carry `data-nosnippet`, so that a search engine quotes a sentence of the page and not a JSON body.

`src/_headers` lets a browser keep the fonts for a year. So a font that changes gets a new file name. The pictures of the makers and the recordings are kept for a day. The page, its style and its scripts are asked for again on every visit, so they always fit each other. The build takes the comments out of the style sheet.

A browser that paints before `live.js` has run would show the three cases one under the other and move them a moment later. So the style sheet hides the first screen below its sentence until the scene is set, and shows it after three seconds if the script does not come. The page does not ask the browser to wait for the script (`blocking="render"`): with a script that never arrives it would stay white. `live.js` stands before `page.js`, because the scene is what a visitor sees first.

## Test it

```bash
python3 -m unittest discover site/tests
```

```bash
docker build -t oxyshow-camera -f site/recorder/browser.Dockerfile site/recorder
```

```bash
docker run --rm --network none -v "$PWD/site:/site" oxyshow-camera python3 /site/tests/browser.py
```

The second test opens `site/dist` at nine widths from 320 to 2560 px, plays the cases, sends the requests by hand, walks through with the keyboard, and repeats with JavaScript off, without WebGL and with reduced motion. At every width it also asks whether a pointer reaches each link and each button, and it saves the file of each recorded case with a click. The container has no network, so a file from another site would fail it. It draws the scene on the processor, so it cannot say how smooth the page is on a real screen. What it expects of the loop and of the dashboard (how many requests, which one is the first that is refused) it reads from the newest folder in `recordings/` and from the rows of the built page, so build the page on the newest recording before this test.

It has groups of checks that can run side by side. Name one or more after the command: `crowd`, `apart`, `stays`, a width such as `320`, `noscript`, `nowebgl`, `lost`, `playing`, `hand`, `address`, `keyboard`, `still`, `board`, `viewer`, `zoom`, `light`, `scrolling`, `files`, `edges`, `turned`. `crowd` is what gathers on the two sides of the ring and knocks at it, and `light` is everything below the first screen that moves. `edges` is what few visitors meet: a script that never comes, paper, forced colours, text twice as large, wider letters, a very low window. `turned` is a slow machine whose phone is turned.
## Record a release

The recorder runs the release itself, not the working tree, against the stand-in provider in `proofs/fake_provider.py`. It publishes no port on the host.

```bash
python3 site/recorder/prepare.py v1.1.13
```

That unpacks the tag into `site/.release/` (ignored by git) and prints the docker commands: start, record, take the pictures, remove. A new tag gets its own folder in `recordings/`, and the build picks the newest one.

The recorder writes nothing when an answer is not the one the case is about or when a request leaves no audit row. It replaces the API key, and all of each made-up secret (a GitHub token, an AWS key, a Slack token) but its first four characters, with a `[cut: ...]` marker, and the context of the agent in the loop too, which is some hundred thousand characters long. It lists every place it did so. No other value is changed. The page names each of these cuts in one sentence (`CUTS` in `build.py`), and the build stops on a marker that it has no words for.

Then make the picture that goes with a link, from the page itself. The first command builds a page without it, the second one takes it:

```bash
python3 site/build.py --draft
```

```bash
docker run --rm --network none -v "$PWD/site:/site" oxyshow-camera python3 /site/tests/browser.py stills
```

A link is shown some 500 px wide. So the picture is taken of a narrow window and enlarged, with one short line in place of the first sentence, and the whole scene.

Last, add the run of the proofs on the release's own commit to `RELEASE_RUNS` in `build.py`. It is the run that the tag started, under Actions.

### The fourth case

`build.py` has a slot for a tool call that waits for a person's approval, with `since` set to 1.2.0. With an older recording the page does not show or mention it. From a 1.2.0 recording on, the build stops until `recordings/<tag>/approval.json` exists. That needs one more function in `recorder/record.py` and a look at `src/live.js`: the scene knows a request that passed, one that was refused and a call that steers Oxy, but not one that waits.

## Launch plan

The page opened on 2 January 2027: steps 1 to 7 are done, and so are the website field and the link in this repository's README. The rest of the list for search engines is still to do.

The README of this repository names both authors with their titles and has three requests to paste, and a test compares both with the page: change them together.

The page links to things that must be there on the day it opens: `docs/`, `SECURITY.md`, the issue tracker, the headings "Quickstart", "Try it in a Codespace" and "Scope and honest limitations" of this README, and each maker's commits in this repository.

For search engines, on the day the page opens and not before:

- set the website field of the GitHub repository to `https://oxy.dev/`, and link the page in the first lines of this repository's README;
- link the page from both makers' own sites, on their About and reference pages. Neither site links to it today;
- add `oxy.dev` to Google Search Console and to Bing Webmaster Tools by a DNS record, and ask each to index the page;
- redirect `www.oxy.dev` to `oxy.dev` in Cloudflare. The rule needs a proxied record to act on: `A`, `www`, `192.0.2.1`;
- put the address into LinkedIn's Post Inspector once, so that LinkedIn takes the new picture, and look at the preview of the link in Slack, X and Telegram;
- set the description, the topics and the social preview picture of the GitHub repository, and link the page from the notes of the release it was recorded on;
- send `sitemap.xml` in both consoles, and look at the queries in Search Console two and six weeks later;
- see that the lab in `docs/workshop` checks out the release that the page was recorded on: the commands on the page end where the lab begins;
- look at the zone's settings for AI crawlers and at the managed `robots.txt` in Cloudflare: either can refuse crawlers at the edge, whatever `src/robots.txt` says. Then read the live `https://oxy.dev/robots.txt`.

1. **Record the release the page opens with.** 1.1.13 is recorded. For a newer one: run the recorder on the tag, make the picture for links, name the release's own run in `RELEASE_RUNS`, look at the page and at the dashboard pictures on a phone, build, run both tests. Both tests read their numbers from the newest recording, so a new one needs no change in them. Delete the older folders in `recordings/` and `stills/` in the same commit.
2. **Let the page build itself.** `.github/workflows/status.yml` writes the `status` branch after every run of the proofs on `main`, and once a day. The page gets a job of its own after that one, with its own `contents: write`, so a page that does not build never holds up `status.json`. The job takes `status.json`, and `models.json` once there is one, from the branch with git: their raw addresses can be some minutes behind. It builds the page, and pushes `dist` as the only commit of a branch `site`, but only when `dist` differs from what is there. The token of the workflow is enough for this, so the repository needs no new key. When the build stops, nothing is pushed, and the last good page stays. The page shows the date of the run, so nearly every run makes a new page, about a hundred a month. The Free plan of Pages has 500 builds a month and does one at a time, and [its limits](https://developers.cloudflare.com/pages/platform/limits/) do not say whether the 500 are for a project or for the whole account.
3. **Create the Cloudflare Pages project** from this repository. Cloudflare's GitHub app is installed once for the whole GitHub account: add this repository to those already selected there, and take none away, because a site whose repository leaves that list may stop updating. Production branch `site`, no build command, output folder `/`. Turn off preview deployments, because their addresses are public. Leave Web Analytics and Rocket Loader off: each of them can add a script to the page. Email Address Obfuscation stays on, so the page has no `mailto:` link: Cloudflare rewrites each one, and the page's own security policy stops the script that would put it back.
4. **Try it on the `pages.dev` address** before any DNS change. Run the workflow by hand, and see that Cloudflare takes the new commit: neither GitHub nor Cloudflare says that a push made with the workflow's token reaches the app. If it does not, do not go on. Then go through the checks below on that address. `src/_headers` keeps `pages.dev` addresses out of search engines, during the trial and after it, and leaves `oxy.dev` alone.
5. **Save the DNS zone first.** Export it in the Cloudflare dashboard, and keep the output of the five `dig` commands below.
6. **Add `oxy.dev` as the custom domain** of the project. Cloudflare then proposes one record, a `CNAME` for the apex. If the apex has an address record or a redirect rule today, that one is replaced. The mail records stay as they are: `MX`, the SPF `TXT`, the DKIM selectors and `_dmarc`. If the zone has `CAA` records, they must allow the certificate authorities that Pages uses.
7. **Wait for the certificate.** Browsers open `.dev` addresses over HTTPS only, so the page is unreachable until it is active.

To check after the launch:

```bash
curl -sI https://oxy.dev/
```

- `200`, and the `Content-Security-Policy` from `src/_headers` is there. An address that does not exist answers `404`.
- The page source has two scripts, `live.js` and `page.js`, and a block of data for search engines. The browser's console is empty. `sitemap.xml`, `robots.txt` and `llms.txt` open.
- The Schema Markup Validator (<https://validator.schema.org/>) reads the data of the page without an error, and URL Inspection in Search Console shows the page as Google sees it. The Rich Results Test has nothing to say here, because the page has no kind of data that it knows.
- In Firefox and in Safari, with a slow connection set in the developer tools, the first screen does not jump while it loads.
- Every link works. The one to `site/recorder` needs this folder on `main`; the ones to the release and to Codespaces need a signed-out browser window.
- The page on a phone and on a desktop: play each case once.
- Mail is as before. Compare with the output from step 5, then send a letter to an `oxy.dev` address and answer it:

```bash
dig +short MX oxy.dev
```

```bash
dig +short TXT oxy.dev
```

```bash
dig +short TXT _dmarc.oxy.dev
```

The remaining two are the DKIM selectors, whose names are in the exported zone.

CI does not run these tests yet: a job for `site/` is a change outside this folder.
