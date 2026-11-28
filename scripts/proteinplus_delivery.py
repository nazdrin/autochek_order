"""ProteinPlus Nova Poshta selection, also used by the standalone BOB worker."""
import asyncio
from dataclasses import dataclass
import re
import time
import unicodedata


def normal(text):
    return " ".join(unicodedata.normalize("NFC", str(text or "")).casefold().replace("’", "'").split())


POINT = re.compile(
    r"(?<!\w)(?P<branch>(?:мобільне\s+)?відділення|отделение)|"
    r"(?<!\w)(?P<locker>поштомат|почтомат)|"
    r"(?<!\w)(?P<pickup>пункт(?:\s+(?:приймання|приема|приёма)[\s–—-]+(?:видачі|выдачи))?)",
    re.I,
)


def point_parts(label):
    head = normal(label).partition(":")[0]
    match = POINT.search(head)
    if not match:
        return None, None
    number = re.match(r'\s*(?:нової пошти\s*)?[«"]?\s*(?:№|#|no\.)\s*([1-9][0-9]*)\b', head[match.end():])
    return match.lastgroup, number[1] if number else None


@dataclass(frozen=True)
class Destination:
    area: str
    city: str
    district: str
    city_type: str
    kind: str
    number: str
    city_ref: str = ""
    branch_ref: str = ""


def destination(order):
    blocks = order.get("ord_delivery_data")
    if isinstance(blocks, dict):
        blocks = [blocks]
    if not isinstance(blocks, list) or len(blocks) != 1 or not isinstance(blocks[0], dict):
        raise ValueError("Нужна одна однозначная доставка")
    d = blocks[0]
    if normal(d.get("provider")) != "novaposhta":
        raise ValueError("Проверьте перевозчика")
    kind, explicit = point_parts(d.get("address"))
    other_kind, other_number = point_parts(order.get("shipping_address"))
    values = {str(v).strip() for v in (d.get("branchNumber"), explicit, other_number) if v not in (None, "")}
    if not kind or other_kind and other_kind != kind or len(values) != 1:
        raise ValueError("Проверьте тип и номер точки Новой почты")
    number = values.pop()
    if not re.fullmatch(r"[1-9][0-9]*", number) or not d.get("cityName") or not d.get("areaName"):
        raise ValueError("Проверьте населённый пункт, область и номер точки")
    return Destination(d["areaName"], d["cityName"], d.get("regionName") or "",
                       d.get("cityType") or "", kind, number, str(d.get("cityRef") or ""),
                       str(d.get("branchRef") or ""))


def area_name(s):
    return re.sub(r"\s+(обл\.?|область)$", "", normal(s))


def district_name(s):
    return re.sub(r"\s+(район|р-н)\.?$", "", normal(s))


CITY_TYPE = re.compile(r"^(місто|м\.|село|с\.|смт\.?|селище(?: міського типу)?)\s+", re.I)


def city_type(s):
    return {"м.": "місто", "м": "місто", "с.": "село", "с": "село", "смт.": "смт",
            "селище міського типу": "смт"}.get(normal(s), normal(s))


def city_matches(label, dest):
    name, _, hint = normal(label).partition("(")
    prefix = CITY_TYPE.match(name)
    if prefix and dest.city_type and city_type(prefix[1]) != city_type(dest.city_type):
        return False
    if CITY_TYPE.sub("", name).strip() != CITY_TYPE.sub("", normal(dest.city)).strip():
        return False
    for part in hint.rstrip(")").split(",") if hint else ():
        part = part.strip()
        if re.search(r"\bобл(?:\.|асть)?$", part):
            if area_name(part) != area_name(dest.area):
                return False
        elif dest.district and district_name(part) != district_name(dest.district):
            return False
    return True


async def selected(page, field):
    return await page.locator("#" + field).evaluate(
        "s => [s.value, (s.selectedOptions[0]?.textContent || '').trim()]"
    )


async def choose(page, field, matches, expected, reference=""):
    control = page.locator("#" + field)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        options = await control.evaluate(
            "s => s.disabled ? [] : [...s.options].filter(o => o.value && !o.disabled).map(o => [o.value,o.text.trim()])"
        )
        hits = [opt for opt in options if matches(opt[1])]
        # Both services can expose the same NP UUID. Compare when the option uses UUIDs.
        uuid_pattern = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
        if re.fullmatch(uuid_pattern, reference, re.I) and hits and all(
            re.fullmatch(uuid_pattern, value, re.I) for value, _ in hits
        ):
            hits = [opt for opt in hits if opt[0].lower() == reference.lower()]
            if not hits:
                raise ValueError(f"Идентификатор Новой почты отличается: {expected}")
        if len(hits) > 1:
            raise ValueError(f"Несколько вариантов для {expected}")
        if hits:
            value, label = hits[0]
            if await selected(page, field) == [value, label]:
                return value, label
            # ProteinPlus loads dependent lists only on a SumoSelect option click.
            box = page.locator(".SumoSelect").filter(has=control)
            await box.locator(".CaptionCont").click()
            option = box.locator("li.opt:not(.disabled)").filter(has_text=re.compile(r"^\s*" + re.escape(label) + r"\s*$"))
            if await option.count() != 1:
                raise ValueError(f"Список на экране отличается: {expected}")
            await option.click()
            if await selected(page, field) == [value, label]:
                return value, label
            break
        await asyncio.sleep(0.15)
    raise ValueError(f"Сайт не подтвердил выбор: {expected}")


async def select_destination(page, dest):
    expected = {}
    for field, match, label in (
        ("selectRegion", lambda s: area_name(s) == area_name(dest.area), dest.area),
        ("selectCity", lambda s: city_matches(s, dest), dest.city),
        ("selectWarehouses", lambda s: point_parts(s) == (dest.kind, dest.number), f"{dest.city} №{dest.number}"),
    ):
        child = {"selectRegion": "selectCity", "selectCity": "selectWarehouses"}.get(field)
        previous = await selected(page, field)
        if child:
            # Some SumoSelect builds update the native options after an AJAX delay.
            await page.evaluate("""id => {
                const old = document.getElementById(id);
                window.d3OptionsChanged = false;
                window.d3OptionObserver?.disconnect();
                window.d3OptionObserver = new MutationObserver(records => {
                    if (document.getElementById(id) !== old ||
                        records.some(r => old && (old === r.target || old.contains(r.target)) && r.type === 'childList'))
                        window.d3OptionsChanged = true;
                });
                window.d3OptionObserver.observe(document.body, {childList:true, subtree:true});
            }""", child)
        reference = {"selectCity": dest.city_ref, "selectWarehouses": dest.branch_ref}.get(field, "")
        expected[field] = await choose(page, field, match, label, reference)
        if child and previous[0] != expected[field][0]:
            await page.wait_for_function("window.d3OptionsChanged === true", timeout=10000)
    await verify_destination(page, expected)
    return expected


async def verify_destination(page, expected):
    if not expected or set(expected) != {"selectRegion", "selectCity", "selectWarehouses"}:
        raise ValueError("Адрес доставки не подтверждён")
    for field, (value, label) in expected.items():
        actual = await selected(page, field)
        if actual != [value, label]:
            raise ValueError(f"Ожидалось «{label}», на сайте «{actual[1]}»")
