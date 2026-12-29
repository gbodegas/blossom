# Blossom

A homework tracker for the stretch between finding out what's due and actually
turning it in.

I'm building Blossom for my teenage daughter. She named it.
Sometimes all she brings home is a title, a date, and a note to check the
textbook. I want her to be able to write that down while she remembers it,
see what else is coming, and ask us for help when she needs it.

[Try the sample](#try-it-locally) · [Take a look](#a-look-inside) ·
[Run it for a household](docs/development.md#running-for-the-household)

<p align="center">
  <a href="docs/assets/student-week.png">
    <img src="docs/assets/student-week.png"
         alt="My week for September 7 to 13, with ways to write down homework, ask for help and see the week's work."
         width="960">
  </a>
</p>

*Her week starts here. She can write down what she remembers, even when
she doesn't have a date yet.*

## What works today

**See what's ahead.** My week brings together work due this week and work
assigned this week that's due later. She can open an assignment to read the
teacher's instructions. When dates disagree, she can see where they came from.

**Catch homework in her own words.** A homework note can wait until she knows
the class or the deadline. Later she or a parent can turn it into an
assignment or link it to one that's already there. Her original words stay
with the note.

**Make room for tonight.** With planning turned on, she can press
**Plan today** to set aside time for the work.
**Too much right now** asks for a shorter plan for today, including if she
makes another plan later that day. She can start while a parent's review is
still to come.

**Bring in what the school said.** A parent can enter one assignment or
paste **School text** in Family review. The review shows what Blossom read
and gives the family a chance to correct it and choose what to save.
If the teacher's note leaves Friday open as a possibility, a parent can
leave the deadline open too.

When screenshot import is on, you can choose screenshots of the school's
homework list. Choosing files sends nothing. With JavaScript on, you can
check each file's name and preview before uploading. After Blossom reads
the screenshots, you can review what it found before saving.

**Check in together.** She can ask a parent for help from her week.
A parent can reply from Family review. On **Grades**, the family can look
at the results the school reported for a class and term. A parent brings
those in by pasting one class's grade report and checking it before Save.

## A look inside

### From a teacher's words to homework

<p align="center">
  <a href="docs/assets/school-text-review.png">
    <img src="docs/assets/school-text-review.png"
         alt="School text review with Tile mosaic, its Thursday due date, and a choice to save it as homework."
         width="960">
  </a>
</p>

*A teacher's note comes back with its words and a date to check.
The family chooses what to save.*

### Finished, with one thing left to do

<p align="center">
  <a href="docs/assets/to-turn-in.png">
    <img src="docs/assets/to-turn-in.png"
         alt="To turn in on a phone, with Tile mosaic, a reminder to put it in the class tray, and the I turned it in button."
         width="340">
  </a>
</p>

*The Geometry work is done. Putting it in the class tray is still on her list.*

She can mark an assignment **Done** when she finishes her part.
If it still needs handing in, she can leave herself a next step in
**To turn in**. It stays there across weeks. **I turned it in** records her
own account of what happened.

## Try it locally

The sample opens on Monday, September 7, 2026, with four made-up assignments.
You can try it without a school login or an API key.

You'll need Git and [uv](docs/development.md#installing-uv).
Blossom runs on Python 3.12 or 3.13. uv can install a supported Python
when it makes the environment.

From a local folder outside OneDrive or another sync service, get the code:

```bash
git clone https://github.com/gbodegas/blossom.git
cd blossom
```

Install the versions in the lockfile:

```bash
uv sync --locked
```

Before starting the sample, check that your terminal has no `BLOSSOM_`
settings already set. Some shell profiles set them even in a new terminal.
These settings take precedence over the sample files. A database,
checkpoint or trace path among them that points outside `.local/sample/`
stops the sample from starting, and the others can change how it runs.
This prints the names of any that are set, and nothing else:

```bash
uv run --no-env-file python -c "import os; [print(k) for k in sorted(os.environ) if k.startswith('BLOSSOM_')]"
```

If it prints any names, stop here and start the sample from a terminal
without them. Otherwise, start the sample:

```bash
uv run --locked --env-file .env.example --env-file data/sample/sample.env uvicorn blossom.app:app --reload
```

To try planning or screenshot reading with the sample, follow
[With uv](docs/development.md#with-uv) in the development guide.

Open [My week](http://127.0.0.1:8000/student/due-this-week) or
[Family review](http://127.0.0.1:8000/parent).
Look for **Sample week**. The first run creates its SQLite files under
`.local/sample/`. Changes you make will still be there when you restart.
Leave the terminal open while you're using Blossom. Press **Ctrl+C** to stop.

For a short tour, open the Geometry assignment in My week.
Choose **Done** and **Save update**, then **Other turn-in options**.
Choose **Still to turn in** and write where the paper needs to go.
After **Save hand-in update**, open **To turn in** to see the step you left.
The [sample guide](docs/development.md#the-sample-week) also walks through
asking a parent for help.

<details>
<summary>Windows PowerShell with Python and pip</summary>

Use the same clone above. Start in a fresh PowerShell window in the
Blossom folder.

**Install once.** Use Python 3.12, or use `py -3.13` on the first line
if you have Python 3.13.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m ensurepip --upgrade
.\.venv\Scripts\python.exe -m pip install -e .
```

If there's no `py` launcher, use the
[guide's fallback](docs/development.md#other-ways-to-start-the-sample).

**Start the sample.** Paste this block from the Blossom folder each time.
It uses your settings file if you have one, then applies the sample's
paths and clock.

```powershell
$settingsFile = if (Test-Path .env) { ".env" } else { ".env.example" }

Get-Content $settingsFile, data\sample\sample.env |
    Where-Object { $_ -match '^\s*[A-Za-z_][A-Za-z0-9_]*=' } |
    ForEach-Object {
        $setting, $value = $_ -split '=', 2
        Set-Item -Path "Env:$($setting.Trim())" -Value $value.Trim()
    }

.\.venv\Scripts\python.exe -m uvicorn blossom.app:app --reload
```

If you edit either settings file, use `KEY=value` without quotes around the
value.

Open My week or Family review at the links above. Start a fresh window
when switching from this sample to a household's settings.

</details>

## What leaves the computer

The week, homework notes, hand-in updates and School text review work
locally. Blossom doesn't contact the school, read email or submit homework.

The homework check-in and its evening reminder start turned off. Turned on,
they only record each reminder on this computer, unless the household also
chooses Apple delivery. Then Blossom sends a short message through Apple's
push service to the one device she enrolled. The message is encrypted for that
device and names no homework. Apple also receives the device's push address
and the contact the household set.
[The homework check-in](docs/development.md#the-homework-check-in) lists the
three delivery modes and their settings.

Two optional features use a paid Anthropic API key:

- **Plan today** sends the work being planned, including applicable school
  instructions, assignment notes, her Not yet updates and planning context.
  Planning sends assignment titles to Anthropic. If she keeps a homework
  note's suggested title, the words she keeps are sent too. The homework
  note itself and its edit history stay in Blossom. Her requests for help
  and hand-in reports stay out of planning calls. Planning prompts and
  responses are also kept locally.
- **Screenshot import** starts turned off. Choosing screenshots and
  previewing them happen in the browser and send nothing.
  **Upload without reading** stores them in Blossom and sends nothing to
  Anthropic. **Upload and read** sends the screenshots that upload added,
  **Replace and read** sends the one new screenshot, and **Read** on a
  screenshot review sends the unread screenshots that page names. The
  reader understands homework lists in the portal and print layouts it was
  built for. A parent checks the reading before saving assignments.

The [sharing guide](docs/development.md#what-the-planner-shares) explains
what goes into each call and what Blossom keeps afterward.

## Learn more

- The [development guide](docs/development.md) covers the sample, local setup
  and the tools for working on Blossom.
- [What the server serves](docs/development.md#what-the-server-serves)
  walks through the student and parent pages.
- [Running for the household](docs/development.md#running-for-the-household)
  covers your own records, time zone and separate sign-ins on the home network.
- [Upgrading and rolling back](docs/development.md#upgrading-and-rolling-back)
  explains how to keep a recoverable copy when you change versions.
- The [architecture notes](docs/architecture.md) explain how FastAPI serves
  the pages, SQLite keeps the records and LangGraph helps make a plan.

## Contributing

Bug fixes, tests and accessibility improvements are welcome.
Please use made-up schoolwork in examples, issues and screenshots.
Before opening a pull request, [run the local checks](docs/development.md#running-the-checks-with-uv).
For a larger feature, open an issue first. Blossom is built for one
household, and I want my daughter to have a say in what it becomes.

## License

The Blossom code is free software under the GNU Affero General Public
License, version 3 or later (`AGPL-3.0-or-later`). Keep the copyright and
license notices when sharing a copy. If you run a modified version for
other people over a network, offer them its corresponding source.
Blossom has a **Source code** link in the footer for this. Point
`SOURCE_URL` in [templating.py](blossom/templating.py) to your modified
source. The full terms are in [LICENSE](LICENSE).

The bundled fonts use the SIL Open Font License 1.1. Their notices travel
with the fonts. See the licenses for [Outfit](blossom/static/fonts/outfit-OFL.txt)
and [Quicksand](blossom/static/fonts/quicksand-OFL.txt).
