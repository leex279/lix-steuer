"""Rules that decide whether a document may count, without AI: text and values in, a verdict out, no I/O.

A wrong amount in a sum costs money, a needless check costs a minute. So every doubt ends in `prüfen`.

Sign of credit notes: Paperless keeps the amount as it was read, with or without a minus, because the reader and the
person write it both ways. Whoever adds up counts a Gutschrift as -abs(amount), see `records.signed`.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from . import model

CENTS = Decimal("0.02")
MAX_AGE_YEARS = 12
HIGHEST_VAT = Decimal("0.27")  # in the EU
# For a rented property these often hold deductible costs, but with several amounts and for the year before. So they
# neither count nor disappear without a person.
STATEMENTS = ("Bescheinigung", "Abrechnung")
# How to decide in the archive. The start page has buttons for it and leaves this part out.
STATEMENT_HOW = f" Stimmt alles, auf „{model.HAND}“ stellen. Soll der Beleg nicht zählen, auf „{model.ABGELEGT}“."
NO_HOUSE = "Keine Ihrer vermieteten Immobilien steht im Text. Für welche ist der Beleg?"
STATEMENT_REASON = (
    "Abrechnung oder Bescheinigung zu einer vermieteten Immobilie: Bitte Betrag und Steuerjahr ansehen." + STATEMENT_HOW
)


FRACTIONS = str.maketrans({"½": " 1/2", "¼": " 1/4", "¾": " 3/4"})  # otherwise "4½" would become "41/2"
DASHES = str.maketrans({"\u00ad": ""} | dict.fromkeys("‐‑‒–—―−", "-"))
UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})


@dataclass(frozen=True)
class Verdict:
    status: str
    year: int | None
    property: str | None
    reasons: tuple[str, ...] = ()


def judge(document: dict, values: dict, properties: model.Properties, today: date) -> Verdict:
    """`document` is the one from Paperless, with the name of its type in `document_type`."""
    text, kind = fold(document.get("content") or ""), document.get("document_type")
    category = model.categories().get(values[model.KATEGORIE])
    created = date.fromisoformat(document["created"][:10]) if document.get("created") else None
    plausible = created is not None and created <= today and created.year >= today.year - MAX_AGE_YEARS
    year = values[model.JAHR] or (created.year if created and plausible else None)
    found = find_properties(text, properties)
    place = values[model.OBJEKT] or (found[0] if len(found) == 1 else None)

    reasons = []
    if kind is None:
        reasons.append("Es ist nicht klar, was für ein Dokument das ist (Dokumenttyp fehlt).")
    if category is None:
        reasons.append("Die Steuerkategorie fehlt oder steht nicht mehr in Ihrer Liste.")
    elif category.name == model.UNKLAR:
        reasons.append("Die Steuerkategorie ist unklar.")
    # A property in the text is proof enough: with the wrong category, the interest on its loan would be filed silently.
    statement = kind in STATEMENTS and ((category is not None and category.rental) or bool(found))
    if statement:
        reasons.append(STATEMENT_REASON)
    if statement or kind in model.INVOICE_TYPES:
        if not plausible:
            reasons.append("Das Datum fehlt, liegt in der Zukunft oder ist sehr alt.")
        elif not _year_in_text(created.year, text):
            reasons.append("Das Jahr des Datums steht nicht im Text.")
        if statement:
            reasons += _statement_amount_reasons(text, values[model.BRUTTO])
        else:
            reasons += _type_reasons(text, kind, category)
            reasons += _amount_reasons(text, kind, values[model.BRUTTO], values[model.NETTO], values[model.MWST])
        if category:
            reasons += _property_reasons(category, values[model.OBJEKT], found)
    elif kind in STATEMENTS and _heading(BILL, text):
        reasons.append("Der Text sieht nach einer Rechnung aus. Ist es eine, bitte als Dokumenttyp „Rechnung“ wählen.")
    status = model.PRUEFEN if reasons else model.AUTO if kind in model.INVOICE_TYPES else model.ABGELEGT
    return Verdict(status, year, place, tuple(reasons))


def plain(text: str) -> str:
    """The text as a person reads it, but with one kind of space, dash and fraction."""
    return unicodedata.normalize("NFKC", text.translate(FRACTIONS)).translate(DASHES)


def fold(text: str) -> str:
    """One spelling for comparing: lower case, ae/oe/ue/ss, plain spaces and plain dashes."""
    return plain(text).casefold().translate(UMLAUTS)


def _year_in_text(year: int, text: str) -> bool:
    return re.search(rf"(?<!\d){year}(?!\d)|\d\s?[./-]\s?{year % 100:02}(?!\d)", text) is not None


# kind of document ------------------------------------------------------------

CREDIT = r"gutschrift|stornorechnung|storno (?:zu|der|von)|rechnungskorrektur|korrekturrechnung|credit note"
CREDIT_HINT = re.compile(CREDIT + r"|storno|gutgeschrieben|erstatt|zurueck|rueckzahlung|credit|refund")
REMINDER = r"mahnung|zahlungserinnerung"
OFFER = r"angebot|kostenvoranschlag|auftragsbestaetigung|lieferschein|pro-?forma"
INVOICE = r"\w*-?rechnung|invoice|quittung|kassenbon|beleg|receipt"
BILL = r"(?!\w*abrechnung)\w*-?rechnung|invoice"  # an account of wages or of a year is no bill


def _heading(words: str, text: str) -> bool:
    """One of the words starts a short line, as a title does."""
    return re.search(rf"^\W*(?:\d\.\s*|letzte\s+)?(?:{words})\w*\b[^\n]{{0,40}}$", text, re.M) is not None


def _type_reasons(text: str, kind: str, category: model.Category | None) -> list[str]:
    if kind == model.GUTSCHRIFT:
        if not CREDIT_HINT.search(text):
            return ["Im Text steht nichts von einer Gutschrift. Ist es eine Rechnung?"]
        if category and category.direction == "einnahme":
            return [
                "Gutschrift bei Einnahmen: Wenn Sie das Geld bekommen haben, bitte als Dokumenttyp „Rechnung“ wählen."
            ]
        return []
    if _heading(CREDIT, text):
        return ["Der Text sieht nach einer Gutschrift aus, nicht nach einer Rechnung."]
    # Invoices name offers and delivery notes as well, but reminders repeat an invoice that is already counted.
    if _heading(REMINDER, text) or (_heading(OFFER, text) and not _heading(INVOICE, text)):
        return ["Der Text sieht nach einem Angebot oder einer Mahnung aus, nicht nach einer Rechnung."]
    if category and category.direction == "einnahme":
        # A small model took the invoice of a supplier for an own one. The amount is right then, but not its sign.
        return ["Die Rechnung steht bei den Einnahmen. Das stimmt nur, wenn Sie das Geld bekommen haben."]
    return []


# amounts ---------------------------------------------------------------------

EURO, OTHER_MONEY = r"(?:€|(?<![a-z])euro?(?![a-z]))", r"(?:[$£]|(?<![a-z])(?:usd|chf|gbp)(?![a-z]))"
CURRENCY = f"(?:{EURO}|{OTHER_MONEY})"
NUMBER = re.compile(
    r"""(?<!\d)(?<!\d[.,:/-])                                   # not inside a longer number or a date
    (?P<whole>\d{1,3}(?:(?P<group>[ ]?[.,'][ ]?|[ ])\d{3}(?!\d)(?:(?P=group)\d{3}(?!\d))*)|\d+)
    (?P<cents>[ ]?[.,][ ]?\d{2}(?!\d)|[.,]-{1,2}(?!\d))?
    (?!\d)(?![.,:/]\d)""",
    re.X,
)
# Not money: percentages, quantities, hours, 14.03.
NOT_MONEY = re.compile(r"\s?(?:%|(?:kwh|mwh|m2|m3|qm|cbm|km|kg|cm|mm|std|stunden|h|stk|stueck|liter|uhr|tage)\b)")
MARKED_BEFORE = re.compile(rf"({CURRENCY})[ ]?-?$")
MARKED_AFTER = re.compile(rf"-?[ ]?({CURRENCY})")
MINUS_BEFORE = re.compile(rf"(?:(?<![\w-])|{CURRENCY})-(?:{CURRENCY}[ ]?)?$")
MINUS_AFTER = re.compile(rf"(?:[ ]?{CURRENCY})?-(?![\w-])")


@dataclass(frozen=True)
class Amount:
    value: Decimal  # without sign
    negative: bool
    foreign: bool
    certain: bool  # False: "1 190,00" may be one number, or a quantity and a price
    label: str  # what stands in front of it, or above it


TOTAL = (
    r"\b(?:gesamt(?:\W?(?:rechnungs)?(?:betrag|summe|preis|brutto))?|rechnungs\W{0,3}(?:end|gesamt)?\W?(?:betrag|summe)"
    r"|end(?:betrag|summe|preis)|(?:gutschrifts?|erstattungs|zahlungs?|zahl|ueberweisungs)\W?betrag|summe|total"
    r"|jahres\W?(?:gebuehr|betrag)|brutto\w*|zu zahlen\w*|zu ueberweisen\w*|zahlbar|amount due|grand total)\b"
)
# Two different amounts next to these words contradict each other. The others also label subtotals.
FINAL = re.compile(
    r"\b(?:gesamt\W?(?:rechnungs)?(?:betrag|summe)|rechnungs\W{0,3}(?:end|gesamt)?\W?(?:betrag|summe)"
    r"|end(?:betrag|summe)|(?:gutschrifts?|zahlungs?|zahl|ueberweisungs)\W?betrag|zu zahlen\w*|amount due"
    r"|grand total)\b"
)
# Words that may stand between a total word and its amount.
FILLER = re.compile(
    r"\b(?:eur|euro|brutto|inkl\w*|incl\w*|einschl\w*|gesetzl\w*|mwst|ust|umsatzsteuer|mehrwertsteuer|vat|tax|von|ueber"
    r"|betrag|betraegt|in|hoehe|ihv|der|die|das|bis|zum|am|den|spaetestens|innerhalb|tagen?|ohne|abzug|faellig|sofort"
    r"|rechnung|zu|zahlen|zahlbar|artikel|positionen|pos|posten|of|is|gesamt|summe|total|amount|due)\b|[\W\d_]"
)
INCLUSIVE = re.compile(r"brutto|inkl|incl|einschl")
TAX = re.compile(r"mwst|\bust\b|umsatzsteuer|mehrwertsteuer|\bvat\b|\btax\b|\bsteuer(?:betrag)?\b")
NET = re.compile(r"netto|\bnet\b")
PARTS = re.compile(
    r"lohn|arbeits(?:kosten|leistung|zeit|stunden|anteil|aufwand)|35 ?a\b|fahrt|haushaltsnah|skonto|rabatt|nachlass"
    r"|gutschein|zwischensumme|sub\W?total|uebertrag|vorjahr|gegeben|rueckgeld|wechselgeld|einzelpreis"
)
# May be higher than the invoice total.
HARMLESS = re.compile(r"gegeben|\bbar\b|versicherungssumme|stammkapital|einheitswert|grundsteuerwert|messbetrag")
PAID = re.compile(
    r"\b(?:abschlag\w*|anzahlung\w*|teilzahlung\w*|teilbetrag|akonto\w*|a-?conto|vorauszahlung\w*|rest(?:betrag|zahlung"
    r"|summe)|offene[rn]? (?:betrag|rest)|noch (?:offen|zu zahlen)\w*|(?:bereits|schon) (?:ge|be|er|ein)\w+"
    r"|(?:erhaltene|geleistete) (?:an)?zahlung\w*|deposit|already paid|balance due"
    r"|teilrechnung\w*|vorleistung\w*|abz\w*\W{1,3}(?:[\w.]+\s+){0,3}\w*rechnung\w*)"
)
NO_VAT = re.compile(
    r"kleinunternehmer|\b19\W{0,3}(?:abs\W{0,3}\d\W{0,3})?ustg|steuerfrei|reverse.charge|ohne umsatzsteuer"
)


def amounts(text: str) -> list[Amount]:
    """Every amount of money in a folded text, with the words that belong to it."""
    foreign_text = not re.search(EURO, text) and re.search(OTHER_MONEY, text) is not None
    # Drawn lines carry no information.
    lines = [(line, _numbers(line)) for line in text.splitlines() if re.search(r"[a-z0-9]", line)]
    result = []
    for (line, numbers), labels in zip(lines, _labels(lines), strict=True):
        for match, label in zip(numbers, labels, strict=True):
            before, after = line[: match.start()], line[match.end() :]
            mark = MARKED_BEFORE.search(before) or MARKED_AFTER.match(after)
            foreign = foreign_text or (mark is not None and not re.match(EURO, mark[1]))
            negative = MINUS_BEFORE.search(before) is not None or MINUS_AFTER.match(after) is not None
            one_number = is_total(label) or MARKED_BEFORE.search(before) is not None
            for value, certain in _readings(match, one_number):
                result.append(Amount(value, negative, foreign, certain, label))
    return result


def _numbers(line: str) -> list[re.Match]:
    result = []
    for match in NUMBER.finditer(line):
        rest = line[match.end() :]
        if NOT_MONEY.match(rest):
            continue
        if not match["cents"]:
            # "1190" alone is no amount, and "1,859 €/l" is a price per litre.
            marked = MARKED_BEFORE.search(line[: match.start()]) or re.match(rf"[ ]?{CURRENCY}(?!\s?/)", rest)
            if not marked or (match["group"] or "").strip() == ",":
                continue
        elif re.fullmatch(r"(?:[0-2]?\d|3[01])\.(?:0\d|1[0-2])", match[0]) and rest.startswith("."):
            continue  # a date without year
        result.append(match)
    return result


def _readings(match: re.Match, one_number: bool) -> Iterable[tuple[Decimal, bool]]:
    """The possible values. With a space inside, the first digits may be a quantity or an item number."""
    group, whole = match["group"] or "", match["whole"]
    cents = re.sub(r"\D", "", match["cents"] or "") or "00"
    joined = Decimal(f"{re.sub(r'\D', '', whole)}.{cents}")
    last = re.split(r"\D+", whole)[-1]
    split = group in (" ", ". ", ", ") and not last.startswith("0") and not one_number
    yield joined, not split
    if split:
        yield Decimal(f"{last}.{cents}"), False


def _labels(lines: list[tuple[str, list[re.Match]]]) -> list[list[str]]:
    """The words in front of each amount; for amounts without words the ones above them."""
    labels = [_in_front(line, numbers) for line, numbers in lines]
    bare = [bool(row) and not any(row) and not _has_words(line) for (line, _), row in zip(lines, labels, strict=True)]
    i = 0
    while i < len(lines):
        end = i
        while end < len(lines) and bare[end]:
            end += 1
        above = i
        while end > i and above > 0 and not lines[above - 1][1] and _has_words(lines[above - 1][0]):
            above -= 1
        heads = [line for line, _ in lines[above:i]]
        if heads and len(labels[i]) > 1:  # a table; its headings are only sure for the first row
            columns = [c for c in re.split(r"\s{2,}|\||\t", heads[-1].strip()) if c.strip()]
            columns = columns if len(columns) == len(labels[i]) else heads[-1].split()
            labels[i] = columns if len(columns) == len(labels[i]) else labels[i]
        elif heads and len(heads) >= end - i and all(len(row) == 1 for row in labels[i:end]):
            # One block of words and one of amounts, as text recognition returns columns.
            block = heads[i - end :]
            values = [next(iter(_readings(numbers[0], True)))[0] for _, numbers in lines[i:end]]
            # If the total is not the highest amount, the two blocks do not fit line by line.
            if len(block) == 1 or all(v == max(values) for v, b in zip(values, block, strict=True) if is_total(b)):
                labels[i:end] = [[label] for label in block]
        i = max(end, i + 1)
    return labels


def _has_words(line: str) -> bool:
    return re.search(r"[a-z]", re.sub(CURRENCY, "", line)) is not None


def _in_front(line: str, numbers: list[re.Match]) -> list[str]:
    row, start = [], 0
    for match in numbers:
        # Wide gaps separate columns; only the nearest one with words belongs to the amount.
        columns = [c for c in re.split(r"\s{3,}|\t|\|", line[start : match.start()]) if _has_words(c)]
        row.append(columns[-1] if columns else "")
        start = match.end()
    for j in range(len(row) - 1):  # "Summe 100,00 19,00 119,00": the last one is the total
        if is_total(row[j]) and not row[j + 1]:
            row[j], row[j + 1] = "", row[j]
    return row


def is_total(label: str) -> bool:
    """The label names the total and nothing else, such as "Gesamtbetrag inkl. 19 % MwSt:"."""
    words = list(re.finditer(TOTAL, label))
    if not words or FILLER.sub("", label[words[-1].end() :]):
        return False
    return not is_part(label)


def is_part(label: str, net: bool = True) -> bool:
    """The label names only a part of the invoice: tax, net, labour, discount, cash given."""
    if PARTS.search(label.replace("ohne abzug", "")):
        return True
    if INCLUSIVE.search(label):
        return False
    return TAX.search(label) is not None or (net and NET.search(label) is not None)


def _mend(text: str) -> str:
    """Put amounts together again that are broken at the decimal comma."""
    return re.sub(rf"(?<=\d),[ ]*\n[ ]*(?=\d\d[ ]?{EURO})", ",", text)


def _statement_amount_reasons(text: str, gross: Decimal | None) -> list[str]:
    """A person decides about the amount anyway. They only need to know if there is nothing to rely on."""
    if gross is None:
        return ["Es wurde kein Betrag in Euro gelesen."]
    if not any(a.value == abs(gross) and a.certain for a in amounts(_mend(text))):
        return ["Der Betrag steht nicht im Text."]
    return []


def _amount_reasons(text: str, kind: str, gross: Decimal | None, net: Decimal | None, vat: Decimal | None) -> list[str]:
    if gross is None:
        return ["Es wurde kein Betrag in Euro gelesen."]
    if gross == 0:
        return ["Der gelesene Betrag ist 0 Euro."]
    credit = kind == model.GUTSCHRIFT
    if credit:
        gross, net, vat = abs(gross), net if net is None else abs(net), vat if vat is None else abs(vat)
    reasons = [] if _parts_fit(gross, net, vat) else ["Netto, MwSt und Brutto passen nicht zusammen."]

    text = _mend(text)
    found = amounts(text)
    same = [a for a in found if a.value == abs(gross) and a.certain]
    if not same:
        return [*reasons, "Der Betrag steht nicht im Text."]
    same = [a for a in same if not a.foreign]
    if not same:
        return [*reasons, "Der Betrag ist nicht in Euro angegeben."]
    if not credit:
        same = [a for a in same if a.negative == (gross < 0)]
        if not same:
            return [*reasons, "Das Vorzeichen des Betrags passt nicht zum Text. Ist es eine Gutschrift?"]
    if not _tax_in_text(found, net, vat):
        reasons.append("Netto und MwSt stehen nicht im Text.")
    doubt = _total_doubt(text, found, same, abs(gross), net, vat)
    return [*reasons, doubt] if doubt else reasons


def _parts_fit(gross: Decimal, net: Decimal | None, vat: Decimal | None) -> bool:
    """Net + VAT = gross. If one is missing, the other must at least be possible."""
    if net is not None and vat is not None:
        return abs(net + vat - gross) <= CENTS and abs(vat) <= abs(net) * HIGHEST_VAT + CENTS
    if net is not None:
        return abs(net) - CENTS <= abs(gross) <= abs(net) * (1 + HIGHEST_VAT) + CENTS
    return vat is None or abs(vat) <= abs(gross) * HIGHEST_VAT / (1 + HIGHEST_VAT) + CENTS


def _tax_in_text(found: list[Amount], net: Decimal | None, vat: Decimal | None) -> bool:
    """A tax the model calculated itself is not on the invoice. With several rates, the sum of two is fine."""
    if not vat:
        return True
    values, vat = {a.value for a in found}, abs(vat)
    return (
        vat in values or (net is not None and abs(net) in values) or any(vat - v in values for v in values if v < vat)
    )


def _total_doubt(
    text: str, found: list[Amount], same: list[Amount], gross: Decimal, net: Decimal | None, vat: Decimal | None
) -> str | None:
    """Why the amount may be something other than the invoice total. It is known to be in the text."""
    others = [a for a in found if a.value not in (0, gross)]
    higher = [a for a in others if a.value > gross]
    if any(PAID.search(a.label) for a in others):
        return "Im Text stehen Abschläge, Anzahlungen oder ein Restbetrag. Bitte prüfen, welcher Betrag zählt."
    if any(re.search(TOTAL, re.sub(r"(?:zwischen|sub)\W?(?:summe|total)", "", a.label)) for a in higher):
        return "Im Text steht ein höherer Gesamtbetrag."
    if _unreadable_total(text):
        return "Der Gesamtbetrag ist im Text nicht richtig lesbar."

    no_vat = NO_VAT.search(text) is not None
    usable = [a.label for a in same if not is_part(a.label, net=not no_vat)]
    if not usable:
        return "Der Betrag ist im Text nur ein Teilbetrag, zum Beispiel Netto, Lohnkosten oder nach Abzug von Skonto."
    totals = [a for a in others if a.certain and is_total(a.label)]
    if any(_is_final(a.label) and not _is_discounted(a.value, gross, text) for a in totals):
        return "Im Text stehen verschiedene Gesamtbeträge."
    if any(is_total(label) and FINAL.search(label) for label in usable):
        return None
    unexplained = [a for a in higher if not HARMLESS.search(a.label)]
    if any(is_total(label) for label in usable):
        safe = not any(a.certain for a in unexplained)
    else:
        change = re.search(r"rueckgeld|wechselgeld", text)
        safe = not unexplained and (_adds_up(found, gross, net, vat) or not (totals or change))
    return None if safe else "Es ist nicht sicher, dass der Betrag der Gesamtbetrag ist."


def _is_final(label: str) -> bool:
    """Not a line of the VAT table such as "Gesamtbetrag 7 %"."""
    return FINAL.search(label) is not None and ("%" not in label or INCLUSIVE.search(label) is not None)


def _is_discounted(value: Decimal, gross: Decimal, text: str) -> bool:
    """The smaller total after cash discount, which most tradesmen print as well."""
    return "skonto" in text and gross * Decimal("0.94") <= value < gross


def _adds_up(found: list[Amount], gross: Decimal, net: Decimal | None, vat: Decimal | None) -> bool:
    """Net and VAT are both in the text and make up the gross amount."""
    values = {a.value for a in found if a.certain}
    if net and vat and abs(net) in values and abs(vat) in values:
        return True
    return any(
        gross - v in values and abs(v * rate / 100 - (gross - v)) <= CENTS
        for v in values
        if gross / 2 < v < gross
        for rate in (19, 7, 16, 5)
    )


def _unreadable_total(text: str) -> bool:
    """A total whose number was damaged by text recognition, such as "Gesamtbetrag 1.19O,00"."""
    for line in text.splitlines():
        total = FINAL.search(line)
        if total and not _numbers(line):
            rest = re.sub(r"\d{1,2}\.\s?\d{1,2}\.(?:\s?\d{2,4})?|\d+(?:[.,]\d+)?\s?%", "", line[total.end() :])
            if re.search(r"\d[\doil]*[.,][\doil]{2,3}(?![\w%])", rest):
                return True
    return False


# properties ------------------------------------------------------------------


def _property_reasons(category: model.Category, chosen: str | None, found: list[str]) -> list[str]:
    others = [name for name in found if name != chosen]
    if not category.rental:
        # `chosen` counts as well: its house may have been deleted from the list meanwhile.
        if named := found or [chosen] * bool(chosen):
            return [f"Im Text steht {_names(named)}, aber die Kategorie gehört nicht zu einer vermieteten Immobilie."]
        return []
    if chosen:
        return [f"Im Text steht auch {_names(others)}."] if others else []
    if not found:
        return [NO_HOUSE]
    if len(found) > 1:
        return [f"Im Text stehen mehrere Immobilien: {_names(found)}. Für welche ist der Beleg?"]
    return []


def _names(names: list[str]) -> str:
    return ", ".join(f"„{name}“" for name in names)


def find_properties(text: str, properties: model.Properties) -> list[str]:
    """Names of the rented properties whose address or reference is in the text."""
    text = fold(text)
    own = {_address_pattern(a) for a in properties.own_addresses}
    found: dict[str, list[model.Property]] = {}
    names = set()
    for item in properties.items:
        if any(re.search(_reference_pattern(r), text) for r in item.references if _reference_pattern(r)):
            names.add(item.name)
        for address in item.addresses:
            pattern = _address_pattern(address)
            # The owner's own address is on every letter and says nothing about the property.
            if pattern in own:
                continue
            if any(_place_fits(text, m, item.place) for m in re.finditer(pattern, text)):
                found.setdefault(pattern, []).append(item)
    for items in found.values():
        # The same street and number in two places: the place decides. If it does not, both stay.
        here = [i for i in items if _place_in_text(i.place, text)] if len(items) > 1 else []
        names |= {i.name for i in here or items}
    return [item.name for item in properties.items if item.name in names]


def same_address(one: str, other: str) -> bool:
    """Two spellings of one street and number. The place does not count."""
    return _address_pattern(one) == _address_pattern(other)


def _address_pattern(address: str) -> str:
    """Finds "Lindenstraße 12" also as "LINDEN-STR. 12", but neither "12a" nor "12-14" nor "12 1/2" nor "112"."""
    address = fold(address).split(",")[0].strip()
    match = re.fullmatch(r"(.*?)\s*(\d+)(?:\s+([13]/[24])|\s*([a-z]?)(?:\s*[-/+]\s*(\d+)\s*([a-z]?))?)", address)
    street, number = (match[1], match) if match else (address, None)
    letters = re.sub(r"[\W_]", "", street)
    letters = re.sub(r"(?:strasse|str)$", "", letters) if letters not in ("strasse", "str") else letters
    has_street = letters != re.sub(r"[\W_]", "", street)
    gap = r"[\s.\-]*"
    pattern = r"(?<![a-z0-9])" + gap.join(map(re.escape, letters))
    if has_street:
        pattern += gap + r"s\s?t\s?r(?:\s?a\s?s\s?s\s?e)?"
    if number is None:
        return pattern + r"(?![a-z0-9])"
    pattern += gap + r"(?:nr\.?\s*)?" + number[2]
    if number[3]:
        return pattern + rf"[ ]+{number[3]}(?!\d)"
    if number[4]:
        pattern += rf"\s?{number[4]}(?![a-z0-9])"
    else:
        pattern += r"(?!\d)(?![ ]?(?!d[ -]{1,2}\d{5})[a-z](?![a-z0-9]))"  # "12 a" is another house, "12 D-12345" is not
    if number[5]:
        return pattern + rf"\s?[-/+]\s?{number[5]}\s?{number[6]}(?![a-z0-9])"
    pattern += r"(?![ ]?[-/+][ ]?\d{1,3}[ ]?[a-z]?(?![\w.]))"  # "12-14" is another house as well
    return pattern + r"(?![ ]+[13]/[24](?!\d|[ ]?(?:zoll|[\"”])))"  # so is "12 1/2", but not in front of an inch


def _reference_pattern(reference: str) -> str | None:
    """The reference as a whole: "4711" is neither in "47110" nor in "4711-2"."""
    parts = re.findall(r"[a-z0-9]+", fold(reference))
    if len("".join(parts)) < model.MIN_REFERENCE:
        return None  # typed into the file by hand; too short, so it would be found by chance
    return (
        r"(?<![a-z0-9])(?<![a-z0-9][-/])(?<!\d[.,])"
        + r"[\s\-./]*".join(parts)
        + r"(?![a-z0-9])(?![-/][a-z0-9])(?![.,]\d)"
    )


def _split_place(place: str) -> tuple[str, str]:
    """Post code and town; both may be empty."""
    match = re.match(r"\s*(\d{5})?\s*(.*?)\s*$", fold(place))
    return match[1] or "", match[2]


def _place_fits(text: str, address: re.Match, place: str) -> bool:
    """A place right behind the address must be the one of the property. Many towns have a Hauptstraße 1."""
    here = re.match(r"([\s,;|·-]*)(?:d\s?-\s?)?(\d{5})(?!\d)([^\n]*)", text[address.end() :])
    if not here:
        return True
    here_code, here_town = here[2], here[3][:60]
    if "\n" in here[1]:
        # Two columns, each with an address and its place below: the place of the second one is the second as well.
        in_front = text[text.rfind("\n", 0, address.start()) + 1 : address.start()]
        second = re.search(r"(?<!\d)(\d{5})(?!\d)([ ]+[a-z][^\n\d]*)", here[3])
        if second and re.search(r"(?<!\d)\d{1,3}[ ]?[a-z]?[\s,;|·-]*$", in_front):
            here_code, here_town = second[1], second[2]
    code, town = _split_place(place)
    return here_code == code if code else town in here_town


def _place_in_text(place: str, text: str) -> bool:
    return any(part and re.search(rf"(?<!\w){re.escape(part)}(?!\w)", text) for part in _split_place(place))
