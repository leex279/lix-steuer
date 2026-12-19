"""Suggests a rented property that is missing in the list, from the text of a document, by rules without AI.

A wrong suggestion costs trust, a missing one only some typing. So an address needs something that speaks for it, and if
two addresses could be meant, there is no suggestion. The person sees the line of the document, can correct everything
and has to confirm. Pure: text and list in, suggestion out, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator
from dataclasses import dataclass, replace
from difflib import SequenceMatcher

from . import checks, model


@dataclass(frozen=True)
class Suggestion:
    address: str  # street and number as the document writes them
    place: str  # "12345 Musterstadt", only the town, or empty
    line: str  # the line of the document with the address
    references: tuple[tuple[str, str], ...]  # label and number; the person decides which ones belong to the property


def suggest(text: str, properties: model.Properties, refused: Collection[str] = ()) -> Suggestion | None:
    """The one unknown house this document is about. `refused` are addresses the person said no to."""
    # Without the own address, a letter to a tenant and one to the owner look the same.
    if not properties.own_addresses or checks.find_properties(text, properties):
        return None
    letter = _Letter(text, properties.own_addresses)
    houses: dict[tuple[str, str], list[_Mention]] = {}
    for mention in letter.mentions:
        if not mention.own:
            houses.setdefault(_normal(mention.address), []).append(mention)
    likely = [
        house
        for house in houses.values()
        if max(map(letter.speaks_for, house)) > max(map(letter.speaks_against, house))
        and not any(checks.same_address(house[0].address, address) for address in refused)
    ]
    if len(likely) != 1:
        return None
    best = max(likely[0], key=letter.speaks_for)
    if any(_alike(best.address, address) for known in properties.items for address in known.addresses):
        return None  # misread, or with another place
    places = [place for mention in likely[0] if (place := letter.place(mention))]
    place = next((p for p in places if p[0].isdigit()), places[0] if places else "")
    # Confirming has to clear this very document, otherwise the person clicks and nothing happens.
    house = model.Property(best.address, (best.address,), place, ())
    if not checks.find_properties(text, replace(properties, items=(house,))):
        return None
    return Suggestion(best.address, place, letter.lines[best.row], _references(letter.lines))


def missing_house(text: str, properties: model.Properties) -> Suggestion | None:
    """The same for who has to know that a house is missing, also as long as the own address is unknown. It may be the
    own home then, so nobody offers to create it before `properties.own_addresses` is filled."""
    own = properties.own_addresses or ("Nirgendwo 0",)
    return suggest(text, replace(properties, own_addresses=own), properties.rejected)


# what an address looks like ---------------------------------------------------

LETTER, NAME = r"[^\W\d_]", r"[A-ZÄÖÜ][^\W\d_]+"
START = r"(?<![\w.-])"
WAY = r"(?i:stra(?:ß|ss)e|str\b\.?|weg|allee|platz|gasse|gässchen|ring|damm|ufer|chaussee|promenade|pfad|stieg)"
ADJECTIVE = (
    r"(?i:alt|neu|gro(?:ß|ss)|klein|ober|unter|mittler|vorder|hinter|inner|äußer|hoh|lang|kurz|breit|schmal|krumm|tief"
    r"|still|schön|rot|grün|wei(?:ß|ss)|schwarz)(?i:e|er|es|en)"
)
# "Straße des Friedens", "Straße des 17. Juni"
OF = re.compile(rf"{START}(?=[A-ZÄÖÜ])(?:{WAY})[ ](?i:des|der)[ ](?:\d{{1,2}}\.[ ])?{NAME}$")
# "Am Stadtpark", "An der alten Mühle"
AT = re.compile(
    rf"{START}(?P<at>(?i:am|an|auf|im|in(?=[ ]de[rn])|zum|zur|unterm?|hinterm?|vorm?|beim?|ob|überm?|oberhalb))[ ]"
    rf"(?:(?i:der|dem|den)[ ])?(?:{ADJECTIVE}[ ])?(?P<name>{NAME}(?:-{NAME})*)$"
)
# "Goethestraße", "Karl-Friedrich-Gauß-Str.", "Alte Landstr.", "Berliner Straße", "Karl Marx Straße"
WAYS = re.compile(
    rf"{START}(?=[A-ZÄÖÜ])(?:(?:{ADJECTIVE}[ ])?(?:{LETTER}+\.?-)*{LETTER}+-?{WAY}"
    rf"|(?:(?P<first>{NAME}|St\.)[ ])?(?P<second>{NAME}(?:-{NAME})*)[ ](?=[A-ZÄÖÜ]){WAY})$"
)
# "Steinacker", "Lange Reihe"
ANY = re.compile(rf"{START}(?:(?=[A-ZÄÖÜ]){ADJECTIVE}[ ])?(?P<name>{NAME}(?:-{NAME})*)$")
# Other words that stand in front of a number.
MONTHS = r"(?i:januar|februar|märz|april|mai|juni|juli|august|september|oktober|november|dezember)"
OTHER_WORD = (
    r"(?:\w*(?:wohnung|haus|geschoss|einheit|eigentum|objekt|zimmer|raum|keller|rechnung|vertrag|nummer|konto|zähler"
    r"|(?:stell|park|arbeits|spiel|sitz)platz)|seite|blatt|anlage|position|pos|abschnitt|postfach|packstation|filiale"
    r"|stock|etage|bad|küche|flur|garten|hof|garage|aufgang|eingang|block|bauteil|gebäude|flurstück|baustelle|team|typ"
    rf"|klasse|quartal|herrn?|frau|firma|{MONTHS})"
)
SUFFIX = r"(?:[A-Za-z](?!\w)|[ ][A-Ha-h](?![\w.]))?"  # "12a", "12 A", but not "12 A. Muster"
HOUSE = re.compile(
    rf"(?<![\d/-])(?<!\d[.,:])(?P<first>\d{{1,3}})"
    rf"(?:[ ][13]/[24](?![ ]?(?:Zoll|[\"”]))"
    rf"|{SUFFIX}(?:[ ]?[-/+][ ]?(?P<last>\d{{1,3}}){SUFFIX}(?!\w|\.[ ]?{LETTER}))?)"
    # No longer number, no date, and no "12 und 14".
    r"(?!\w|[.,:/-]\d|\.[ ]\d|[ ](?:und|u\.|&|sowie)[ ]\d{1,3}(?![\w.,]))"
)
MEASURE = re.compile(rf"{checks.NOT_MONEY.pattern}|\s?{checks.CURRENCY}")

TOWN = (
    rf"(?:(?i:bad|sankt|st\.|markt|gro(?:ß|ss)|klein|alt|neu|burg)[ ])?{NAME}(?:-{NAME})*"
    rf"(?:[ ](?i:an[ ]der|am|ob[ ]der|[aio]\.[ ]?(?:d\.)?)[ ](?!{MONTHS}\b){NAME})?"
)
PLACE = rf"(?:D[ ]?-[ ]?)?(?<!\d)(?P<code>\d{{5}})(?!\d)[ ]+(?P<town>{TOWN})"

# what speaks for it, and what against it

LABEL = (
    r"(?:\w*objekt(?:e?s)?|liegenschaft(?:en)?|bauvorhabens?|bv|\w*grundstücks?|anwesens?|lage|belegen|kommission|mietsache"
    r"|\w*standort|lieferung an|betreff|betr\.|betrifft|(?:leistungs|ausführungs|arbeits|einsatz|montage|bau|liefer"
    r"|versand|verbrauchs|abnahme|entnahme|anschluss|mess|versicherungs|risiko|objekt|gebäude|anlagen)"
    r"-?(?:ort(?:es)?|stelle|adresse|anschrift))"
)
NOUN = (
    r"(?:\w*wohnung(?:en)?|whg\.?|\w*einheit|apartment|appartement|(?:\w*(?:miets?|familien|geschäfts|treppen))?haus(?:es)?"
    r"|doppelhaus\w*|\w*hälfte|\w*gebäudes?|immobilie|\w*(?:wohnungs|teil)eigentums?|\w*eigentümergemeinschaft"
    r"|(?-i:WEG)|laden(?:lokal|geschäft)?s?|büroräume|bürofläche|garage|vermietet\w*|miet(?:vertrag|verhältnis)\w*"
    r"|mietverwaltung|mieter(?:in|s)?|\w*geschoss)"
)
ALONE = r"(?![\w-])"  # not "Objektnummer" or "Haus- und Grundstücksverwaltung"
DELIVERY = re.compile(r"(?i)\b(?:(?:liefer|versand|montage|einsatz|objekt)-?(?:adresse|anschrift|ort)|lieferung an)\b")
UNIT = re.compile(
    rf"(?i)\W*(?:(?:in[ ])?{PLACE}\W*)?(?:whg|wohnung|wohneinheit|we[ ]?\d|(?:eg|dg|ug)\b"
    r"|\d{1,2}\.?[ ]?(?:og|etage|stock|obergeschoss)\b|(?:erd|dach|ober)geschoss|(?:hinter|vorder|treppen)haus|gewerbe)"
)
PERSON = re.compile(r"(?i)(?:herrn|frau|familie|fam\.|eheleute)(?!\w)")
HOME = re.compile(
    r"(?i)\b(?:wohnhaus(?:es)?|einfamilienhaus(?:es)?|eigenheim\w*|wohnhaft|privat\w*|filiale|niederlassung"
    r"|geschäftsstelle|ausstellung|abholung|neue anschrift)\b"
)
SENDER = re.compile(
    r"(?i)\b(?:tel|telefon|fax|telefax|iban|bic|geschäftsführ\w*|inh|inhaber(?:in)?|amtsgericht|handelsregister)\b"
    r"|steuer-?n(?:umme)?r|ust-?id|@|www\.|(?-i:\b(?:GmbH|mbH|AG|KG|OHG|GbR|UG|eG|SE|e\.[ ]?K\.|e\.[ ]?V\.))(?!\w)"
)
SENTENCE_END = re.compile(r"[a-zäöüß]{3}[.!?][ ]+[A-ZÄÖÜ]")


@dataclass(frozen=True)
class _Mention:
    address: str
    row: int
    start: int
    end: int
    own: bool
    sure: bool  # False: "Steinacker 17" looks like any other word with a number


class _Letter:
    """The lines of a document and the addresses in them."""

    def __init__(self, text: str, own_addresses: Collection[str]):
        self.lines = _lines(text)
        self.rows = [list(_mentions(row, line, own_addresses)) for row, line in enumerate(self.lines)]
        self.mentions = [mention for row in self.rows for mention in row]
        self.first_own = next((m.row for m in self.mentions if m.own), None)
        self.towns = {_short(m["town"]) for line in self.lines for m in re.finditer(PLACE, line)}

    def speaks_for(self, mention: _Mention) -> int:
        """2: a label, or the owner writes to somebody who lives there. 1: a word such as "Mietwohnung"."""
        before, above = self._in_front(mention)
        if not mention.sure and not self.place(mention) and not re.search(rf"(?i)\b{LABEL}\W*$", before or above):
            return 0
        if _speak(LABEL, before, above) or self._below_heading(mention) or self._to_tenant(mention):
            return 2
        return 1 if _speak(NOUN, before, above) or UNIT.match(self.lines[mention.row][mention.end :]) else 0

    def speaks_against(self, mention: _Mention) -> int:
        """2: somebody else's home. 1: the sender, whose address may stand below a label by chance."""
        if any(map(HOME.search, self._in_front(mention))):
            return 2
        letterhead = self.first_own is not None and mention.row < self.first_own
        beside = self.lines[mention.row][max(mention.start - 100, 0) : mention.end + 100]
        return 1 if letterhead or SENDER.search(beside) else 0

    def place(self, mention: _Mention) -> str:
        """Post code and town beside the address, only the town if the letter names it elsewhere too, or nothing."""
        line, row = self.lines[mention.row], self.rows[mention.row]
        above = self.rows[mention.row - 1] if mention.row else []
        below = self.lines[mention.row + 1] if mention.row + 1 < len(self.lines) else ""
        following = next((m for m in row if m.start > mention.start), None)
        before, after = line[: mention.start][-75:], line[mention.end : following.start if following else None]
        found = re.match(rf".{{0,45}}?{PLACE}", after)
        columns = list(re.finditer(PLACE, below)) if re.match(PLACE, below) else []
        if not found and columns and (len(row) == 1 or len(columns) > 1):
            found = columns[0 if row[0] is mention else -1]  # two addresses side by side have two places below them
        if not found and not above:
            found = re.search(rf"{PLACE}[ ]?[,:;-]?[ ]?$", before)
        if found:
            return f"{found['code']} {found['town']}"
        behind = re.match(rf"[ ]?(?:[,(·-][ ]?)?(?:in[ ])?(?P<town>{TOWN})", after)
        in_front = re.search(rf"(?<!\w)(?P<town>{TOWN})[ ]?[,:][ ]?$", before)
        return next((m["town"] for m in (behind, in_front) if m and _short(m["town"]) in self.towns), "")

    def _in_front(self, mention: _Mention) -> tuple[str, str]:
        """The words in front of an address, and the line above if the address starts its line."""
        row = mention.row
        alone = mention.start == 0 and row > 0 and not self.rows[row - 1]
        return self.lines[row][: mention.start][-75:], self.lines[row - 1][-75:] if alone else ""

    def _below_heading(self, mention: _Mention) -> bool:
        """Below "Lieferadresse", with a name in between. The own address may stand in the other column."""
        for row in range(mention.row - 1, max(mention.row - 5, -1), -1):
            if not all(m.own for m in self.rows[row]):
                return False
            if DELIVERY.search(self.lines[row]):
                return True
        return False

    def _to_tenant(self, mention: _Mention) -> bool:
        """The recipient of a letter that also names the own address."""
        names = self.lines[max(mention.row - 3, 0) : mention.row]
        return (
            self.first_own is not None
            and mention.start == 0
            and self.place(mention)[:1].isdigit()
            and any(PERSON.match(name) for name in names)
        )


def _lines(text: str) -> list[str]:
    """The lines with text, and addresses put together again that go on in the next one."""
    lines = (" ".join(line.split()) for line in checks.plain(text).split("\n"))
    text = "\n".join(filter(None, lines))
    text = re.sub(r"(?<=\w)-\n(?=[a-zäöüß])", "", re.sub(r"(?<=\w)-\n(?=[A-ZÄÖÜ])", "-", text))
    text = re.sub(rf"(?<=[a-zß])\n(?=(?=[A-Z]){WAY}[ ]\d)", " ", text)  # "Breite" and "Straße 56"
    return [line.strip(" |") for line in text.split("\n")]


def _mentions(row: int, line: str, own_addresses: Collection[str]) -> Iterator[_Mention]:
    for number in HOUSE.finditer(line):
        if number["last"] and int(number["last"]) <= int(number["first"]):
            continue  # "12 - 3 Zimmer"
        if MEASURE.match(checks.fold(line[number.end() : number.end() + 12])):
            continue
        offset = max(number.start() - 70, 0)
        front = re.sub(r"(?:[ ]?\b(?i:nr)\.?)?[ ]?$", "", line[offset : number.start()])
        if street := _street(front):
            start, name, sure = street
            address = f"{name} {number[0]}"
            own = any(_alike(address, other) for other in own_addresses)
            yield _Mention(address, row, offset + start, number.end(), own, sure)


def _street(front: str) -> tuple[int, str, bool] | None:
    """The street at the end of the words in front of a house number: where it starts, its name, and if it is sure."""
    if match := OF.search(front):
        return match.start(), match[0], True
    if match := AT.search(front):
        # "in der Goethestraße" and "im Rosenweg" belong to the sentence, "Am Kirchweg" is a name.
        sentence = match["at"][0].islower() or match["at"].casefold() == "in"
        if not (sentence and re.search(rf"{WAY}$", match["name"])):
            if _is_other_word(match["name"]):
                return None
            return match.start(), match[0][0].upper() + match[0][1:], not sentence
    if match := WAYS.search(front):
        # The word in front belongs to "Karl Marx Straße", but not to "Objekt Berliner Straße".
        alone = match["first"] and (
            _is_other_word(match["first"]) or re.fullmatch(rf"\w+er|{ADJECTIVE}", match["second"])
        )
        start = match.start("second") if alone else match.start()
        if re.match(rf"{ADJECTIVE}(?<=n)[ ]", front[start:]) or _is_other_word(match["second"] or front[start:]):
            return None  # "in der Alten Landstraße" has another name, "Stellplatz" and "Garage Platz" are none
        return start, front[start:], True
    match = ANY.search(front)
    if match is None or len(match["name"]) < 4 or _is_other_word(match["name"]):
        return None
    return match.start(), match[0], False


def _is_other_word(word: str) -> bool:
    return re.fullmatch(rf"(?i){LABEL}|{NOUN}|{OTHER_WORD}", word) is not None


def _speak(words: str, before: str, above: str) -> bool:
    """One of the words stands in front of the address in the same sentence, or ends the line above."""
    found = list(re.finditer(rf"(?i)\b{words}{ALONE}", before))
    if found and not SENTENCE_END.search(before[found[-1].end() - 3 :]):
        return True
    return re.search(rf"(?i)\b{words}(?:[ ][a-zäöüß]+)*[ ]?:?$", above) is not None


def _alike(one: str, other: str) -> bool:
    """The same address, even if text recognition took a letter or two for others."""
    (a, number), (b, other_number) = _normal(one), _normal(other)
    if number != other_number:
        return False
    changes = [step for step in SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if step[0] != "equal"]
    return sum(max(a2 - a1, b2 - b1) for _, a1, a2, b1, b2 in changes) <= 2


def _normal(address: str) -> tuple[str, str]:
    """Letters of the street and number, the same for "Goethestr. 12 - 14" and "Goethe-Straße 12/14"."""
    street, number = re.fullmatch(r"(\D*)(.*)", checks.fold(address).split(",")[0].strip(), re.S).groups()
    street = re.sub(r"str$", "strasse", re.sub(r"[\W_]", "", street))
    return street, re.sub(r"\W+", "/", re.sub(r"(?<=\d) (?=[a-z])", "", number))


def _short(town: str) -> str:
    """The same for "Neustadt a. d. Probe" and "Neustadt an der Probe"."""
    return re.split(r" (?:a|am|an|i|o|ob)\b", checks.fold(town))[0]


# numbers of the property --------------------------------------------------------

# Only labels of something that stays with the house. A customer number also stands on bills for the own home.
PROPERTY = (
    r"(?:darlehens?|versicherungsschein|police|kassenzeichen|buchungszeichen|vertrags?|marktlokation|malo|messlokation"
    r"|zählpunkt|zähler|liegenschafts?|objekt|eigentümer)"
)
# Also "Kunden- und Vertragsnummer".
CUSTOMER = rf"(?:kunden?|debitor(?:en)?|mandant(?:en)?|mitglieds?)(?:\S*(?:[ ](?:und|u\.|&|/))?[ ]?{PROPERTY})?"
# "77 041 563", but without the reading behind it: "8813-0472 366 m³"
GROUP = r"[ ]\d{2,}(?!\d|[.,]\d|[ ](?:m3|kwh|mwh))"
VALUE = rf"(?P<value>(?-i:[A-Z0-9]+)(?:[-./](?-i:[A-Z0-9]+)|{GROUP})*)(?!\w|[-./,]\w)"


def _references(lines: list[str]) -> tuple[tuple[str, str], ...]:
    """Numbers that would also find the next letter about this house, each with the label in front of it."""
    customer = {re.sub(r"\W", "", found["value"]) for found, _ in _numbers(CUSTOMER, lines)}
    result: dict[str, str] = {}
    for found, behind in _numbers(PROPERTY, lines):
        value = found["value"]
        if re.sub(r"\W", "", value) in customer or re.fullmatch(r"\D+|\d{1,2}\.\d{1,2}(?:\.\d{2,4})?", value):
            continue  # also no word and no date
        if re.match(PLACE, value + behind) or MEASURE.match(checks.fold(behind)):
            continue
        house = model.Property("", (), "", (value,))
        if checks.find_properties(found[0] + behind, model.Properties((), (house,))):
            result.setdefault(value, found["label"])
    return tuple((label, value) for value, label in result.items())


def _numbers(labels: str, lines: list[str]) -> Iterator[tuple[re.Match[str], str]]:
    """Every number with its label, and the text behind it."""
    number = re.compile(
        rf"(?i)(?<!\w)(?P<label>{labels}(?:[ ]?-?[ ]?(?:nr|nummer|konto)(?!\w)\.?)?)[ ]?:?[ ]"
        rf"(?:(?:nr|nummer)\b\.?:?[ ]?)?{VALUE}"
    )
    for line in lines:
        for match in number.finditer(line):
            yield match, line[match.end() : match.end() + 30]
