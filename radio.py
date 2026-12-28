#!/usr/bin/env python3
"""radio.py - build a hands-free audio episode from Anki cards.

Read-only on Anki: only queries AnkiConnect and reads media files. It never
grades, edits or syncs, and generated clips stay in a temp folder.

    python3 radio.py --today --out ~/some/folder/episode.m4a       # due + new (daily job)
    python3 radio.py --count 10 --out ~/some/folder/episode.m4a    # extra practice mix

Per card: question, pause, answer, example, gap, answer again, shadowing gap.
Hard cards return ~5 cards later and at the end; with --today, hard and new cards
return once.
"""
import argparse, datetime, itertools, json, os, random, re, shutil, subprocess, sys, tempfile, wave
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ankicli
from ankicli import invoke, _CJK_RE, _voice_chunks as voices

RATE = 44100
BASE = ('(note:"AnkiCardCreator Basic" or note:"AnkiCardCreator Cloze") '
        '-is:suspended -is:new -is:due ')
POOLS = [("hard", "(rated:7:1 or rated:7:2)"), ("new", "introduced:3"),
         ("lapsed", "prop:lapses>=2")]
CLOZE = re.compile(r"\{\{c(\d+)::(.*?)(?:::(.*?))?\}\}", re.S)


HISTORY = os.path.expanduser("~/Library/Application Support/anki-radio/history.json")
QUEUE_PY = os.path.expanduser("~/Library/Application Support/anki-radio/venv/bin/python")
ABBR = re.compile(r"\b(sb|sth)\b", re.I)


def expand(text):
    """sb/sth would be read out as letters."""
    text = re.sub(r"\bsb\s*/\s*sth\b", "somebody or something", text, flags=re.I)
    text = re.sub(r"\bsth\s*/\s*sb\b", "something or somebody", text, flags=re.I)
    return ABBR.sub(lambda m: "somebody" if m[0].lower() == "sb" else "something", text)


def key_phrase(text):
    """The answer without its trailing examples, for the short repeat."""
    return re.split(r"\s*(?:,?\s*\be\.g|\bfor example\b|[.!?;:]\s|。|；)", text, maxsplit=1)[0] or text


def bilingual(html):
    return expand(ankicli._bilingual(html) or "")


def sounds(html):
    return {l: f for l, f in re.findall(r'data-l="([^"]+)" data-src="([^"]+)"', html)}


class Audio:
    def __init__(self, tmp, media):
        self.tmp, self.media, self.ids = tmp, media, itertools.count(1)

    def _path(self, ext):
        return os.path.join(self.tmp, f"{next(self.ids)}.{ext}")

    def pcm(self, path):
        out = self._path("wav")
        # trim edge silence so the pauses are exactly what we ask for
        trim = "silenceremove=start_periods=1:start_threshold=-50dB"
        subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-af",
                        f"{trim},areverse,{trim},areverse", "-ar", str(RATE),
                        "-ac", "1", "-c:a", "pcm_s16le", out], check=True)
        with wave.open(out) as w:
            return w.readframes(w.getnframes())

    def file(self, name):
        p = os.path.join(self.media, name)
        return self.pcm(p) if os.path.isfile(p) else None

    def say(self, text):
        clips = []
        for zh, chunk in voices(text):
            if zh:
                out = ankicli._say_zh(chunk, self._path("zh"))
            else:
                out, txt = self._path("aiff"), self._path("txt")
                with open(txt, "w") as f:
                    f.write(chunk)
                subprocess.run(["say", "-o", out, "-f", txt], check=True)
            clips.append(self.pcm(out))
            if len(clips[-1]) < RATE * 2 * .1:      # `say` writes empty audio, not an error
                sys.exit(f"No speech produced for a {'Chinese' if zh else 'English'} phrase; "
                         "check the voice.")
        return silence(.25).join(clips)

    def field(self, html, *names):
        """Existing audio for a field, or fresh speech for Chinese or sb/sth."""
        if _CJK_RE.search(html) or ABBR.search(re.sub(r"<[^>]+>", " ", html)):
            return self.say(bilingual(html))
        parts = [self.file(n) for n in names if n]
        return silence(.6).join(parts) if parts and None not in parts else None


class Dry(Audio):
    """Same decisions as Audio without making sound: used to choose cards fast."""
    def file(self, name):
        return b"x" if os.path.isfile(os.path.join(self.media, name)) else None

    def say(self, text):
        return b"x" if voices(text) else b""


def silence(sec):
    return b"\0\0" * int(RATE * sec)


def prepare(card, au):
    """-> dict(title, q, a, ex, again) of PCM, or None if it can't work by ear."""
    F = {k: v["value"] for k, v in card["fields"].items()}
    if any("<img" in v for v in F.values()):
        return None
    # spelling and written fill-in-the-gap questions only work on screen
    front = F.get("Text") or F.get("Front") or ""
    if F.get("Type") == "Spelling" or re.search(r"\bspell|__", front, re.I):
        return None
    zh = bool(_CJK_RE.search(front))
    example = au.field(F["Example"], sounds(F["Example"]).get("example"))
    if "Text" in F:
        n, hints = str(card["ord"] + 1), []

        def sub(m):
            if m[1] != n:
                return m[2]
            if m[3] and m[3] not in hints:
                hints.append(m[3])
            return " blank "
        q = bilingual(CLOZE.sub(sub, F["Text"]))
        hint = bilingual("; ".join(hints))
        if hint:
            q = q.rstrip(" .") + ". Hint: " + hint
        s = sounds(F["Extra"])
        qa, aa = au.say(q), au.field(F["Text"], s.get("sentence"))
        ex = example or au.field(F["Extra"], s.get("explanation"))
        again = aa
    else:
        qf, s = sounds(F["FrontAudio"]).get("question"), sounds(F["Back"])
        if F.get("Type") == "Pronunciation" or "[sound:" in front or not bilingual(front):
            return None
        q, ex = bilingual(front), example
        qa = au.field(front, qf) if qf else au.say(q)
        aa = au.field(F["Back"], s.get("term"), s.get("answer"))
        term = s.get("term")
        again = au.file(term) if term and not re.search(r"-(sb|sth)-", term) else None
        hl = re.search(r'<span class="hl">(.*?)</span>', F["Back"], re.S)
        if not again:                   # long explanation: repeat only the key phrase
            again = au.say(bilingual(hl[1]) if hl else key_phrase(bilingual(F["Back"])))
    if not qa or not aa:
        return None
    return dict(title=q, q=qa, a=aa, ex=ex, again=again or aa, zh=zh)


def pick(count, dry, chinese=0, recent=()):
    """Choose cards -> [(pool, card)]. Recently played notes are a last resort."""
    main = count - chinese
    # hard : new : lapsed = 4 : 3 : 3, topped up from whatever is left
    quota = {"hard": round(main * .4), "new": round(main * .3)}
    quota["lapsed"] = main - sum(quota.values())
    quota["chinese"] = chinese
    seen, chosen, spare, old = set(), {}, [], []
    for pool, query in POOLS + ([("chinese", "")] if chinese else []):
        cards = invoke("cardsInfo", cards=invoke("findCards", query=BASE + query))
        if pool == "chinese":
            cards = [c for c in cards if _CJK_RE.search(
                (c["fields"].get("Text") or c["fields"].get("Front"))["value"])]
        cards.sort(key=lambda c: (-c["lapses"], c["cardId"]))
        # alternate Basic and Cloze so one type doesn't crowd out the other
        kinds = [[c for c in cards if ("Text" in c["fields"]) == t] for t in (False, True)]
        chosen[pool] = []
        for c in [k[i] for i in range(len(cards)) for k in kinds if i < len(k)]:
            if c["note"] in seen:
                continue
            if c["note"] in recent:
                old.append((pool, c))
            elif len(chosen[pool]) >= quota[pool]:
                if pool != "chinese":
                    spare.append((pool, c))
            elif prepare(c, dry):
                seen.add(c["note"])
                chosen[pool].append((pool, c))
    for pool, c in spare + old:
        if sum(map(len, chosen.values())) >= count:
            break
        if c["note"] not in seen and prepare(c, dry):
            seen.add(c["note"])
            chosen[pool].append((pool, c))
    lists, order = list(chosen.values()), []
    while any(lists):
        order += [l.pop(0) for l in lists if l]
    return order


def pick_today(dry, deck, tomorrow=False):
    """Everything due plus the day's new cards, as Anki will serve them.
    -> ([(pool, card)], cards left out because they don't work by ear)"""
    base = f'"deck:{deck}" -is:suspended -is:buried '
    try:
        cmd = [QUEUE_PY, os.path.join(os.path.dirname(os.path.abspath(__file__)), "anki_queue.py"),
               deck] + ["--tomorrow"] * tomorrow
        q = json.loads(subprocess.run(cmd, check=True, capture_output=True, text=True,
                                      timeout=60).stdout)
        due, new = q["due"], q["new"]
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        print(f"Exact queue unavailable ({type(e).__name__}); new cards are a guess today. "
              "Anki updated? See anki_queue.py.")
        due = invoke("findCards", query=base + ("-is:new prop:due<=1" if tomorrow else "is:due"))
        n = (invoke("getDeckConfig", deck=deck)["new"]["perDay"] if tomorrow else
             next(iter(invoke("getDeckStats", decks=[deck]).values()))["new_count"])
        new = sorted(invoke("findCards", query=base + "is:new"))[:n]
    hard = set(invoke("findCards", query=base + "(rated:7:1 or rated:7:2)"))
    cards = [("hard" if c["cardId"] in hard else "due", c) for c in invoke("cardsInfo", cards=due)]
    cards += [("new", c) for c in invoke("cardsInfo", cards=new)]
    random.Random(str(datetime.date.today())).shuffle(cards)
    ok = [(p, c) for p, c in cards
          if c["modelName"] in (ankicli.BASIC_MODEL, ankicli.CLOZE_MODEL) and prepare(c, dry)]
    return ok, len(cards) - len(ok)


def load_history():
    try:
        with open(HISTORY) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save_history(hist, out, notes):
    """{episode path: {date, notes}} - note ids only, kept for 30 days."""
    today = datetime.date.today()
    hist[out] = {"date": today.isoformat(), "notes": notes}
    cutoff = (today - datetime.timedelta(days=30)).isoformat()
    os.makedirs(os.path.dirname(HISTORY), exist_ok=True)
    with open(HISTORY, "w") as f:
        json.dump({k: v for k, v in hist.items() if v["date"] >= cutoff}, f)


def playlist(order, repeat=("hard",), final=True):
    """[(card, is_repeat)]: cards in `repeat` pools return 5 cards later, and at the end."""
    items, due = [], []
    for i, c in enumerate(order):
        items.append((c, False))
        if c["pool"] in repeat:
            due.append((i + 5, c))
        items += [(d, True) for t, d in due if t == i]
        due = [(t, d) for t, d in due if t > i]
    items += [(d, True) for _, d in due]
    recent = [c for c, _ in items[-2:]]     # don't replay a card that was only just played
    tail = [c for c in order if c["pool"] in repeat] if final else []
    return items + [(c, True) for c in tail if not any(c is r for r in recent)]


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--count", type=int, default=30)
    ap.add_argument("--pause", type=float, default=5)
    ap.add_argument("--chinese", type=int, default=0,
                    help="reserve this many of --count for Chinese-cue cards")
    ap.add_argument("--zh-voice", default=ankicli.ZH_VOICE)
    ap.add_argument("--today", action="store_true", help="all due cards + today's new cards")
    ap.add_argument("--tomorrow", action="store_true", help="preview of tomorrow's --today")
    ap.add_argument("--deck", default="English", help="deck for --today")
    ap.add_argument("--fresh-days", type=int, default=3,
                    help="avoid cards played in this many past days")
    ap.add_argument("--out", required=True)
    ap.add_argument("--title", default="Anki Radio")
    a = ap.parse_args()
    ankicli.ZH_VOICE = a.zh_voice
    out = os.path.abspath(os.path.expanduser(a.out))
    hist = load_history()
    since = (datetime.date.today() - datetime.timedelta(days=a.fresh_days)).isoformat()
    recent = {n for k, v in hist.items() if k != out and v["date"] >= since for n in v["notes"]}
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        media = invoke("getMediaDirPath")
        au, dry, daily = Audio(tmp, media), Dry(tmp, media), a.today or a.tomorrow
        if daily:
            picked, left_out = pick_today(dry, a.deck, a.tomorrow)
            print(f"{len(picked)} cards; {left_out} left out (spelling or no usable audio)")
            if not picked:
                print("Nothing to play today.")
                return
        else:
            picked = pick(a.count, dry, a.chinese, recent)
        with ThreadPoolExecutor(4) as ex:
            made = list(ex.map(lambda pc: prepare(pc[1], au), picked))
        order = [{**m, "pool": p, "note": c["note"]} for (p, c), m in zip(picked, made) if m]
        if not order:
            sys.exit("No suitable cards found.")
        pcm, meta = bytearray(), [";FFMETADATA1", f"title={a.title}", "artist=Anki Radio"]
        for i, (c, rep) in enumerate(
                playlist(order, ("hard", "new"), final=False) if daily else playlist(order), 1):
            start = len(pcm) // 2
            pcm += c["q"] + silence(a.pause) + c["a"]
            if not rep and c["ex"]:
                pcm += silence(1) + c["ex"]
            pcm += silence(2) + c["again"] + silence(3)
            t = re.sub(r"([=;#\\])", r"\\\1", " ".join(c["title"].split())[:60])
            meta += ["[CHAPTER]", f"TIMEBASE=1/{RATE}", f"START={start}",
                     f"END={len(pcm)//2}", f"title={i}. {'(again) ' if rep else ''}{t}"]
            print(f"{start/RATE:6.0f}s {c['pool']:6} {'repeat' if rep else 'first '} {c['title'][:90]}")
        raw, mf, done = (os.path.join(tmp, n) for n in ("all.wav", "meta.txt", "done.m4a"))
        with wave.open(raw, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
            w.writeframes(bytes(pcm))
        with open(mf, "w") as f:
            f.write("\n".join(meta) + "\n")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", raw, "-i", mf, "-map", "0:a",
                        "-map_metadata", "1", "-map_chapters", "1", "-c:a", "aac", "-b:a", "96k",
                        "-movflags", "+faststart", done], check=True)
        shutil.move(done, out)          # only a finished episode reaches iCloud
    if not daily:
        save_history(hist, out, [c["note"] for c in order])
    print(f"{len(order)} cards, {len(pcm)/2/RATE/60:.1f} min -> {out}")


if __name__ == "__main__":
    main()
