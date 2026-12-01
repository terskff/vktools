# -*- coding: utf-8 -*-
"""
VK Tools | Маркировать помещения АР | 2.1
Revit 2023 / pyRevit / IronPython 2.7

Обычный запуск:
  - помещения выбираются только из одного указанного экземпляра RVT-связи;
  - этаж АР сопоставляется по имени уровня, затем по локальной отметке (с защитой от неоднозначности);
  - учитываются стадия, граница обрезки и уже поставленные марки;
  - марки создаются в основной модели, с отдельной подтранзакцией на помещение.

ЕСЛИ СОЗДАНО 0 МАРОК:
  - обязательно запускается расширенная диагностика (даже если кандидатов нет);
  - вычисляется, какой фильтр исключил помещения, с примерами и уровнями;
  - тестируются реальные вызовы NewRoomTag в ОТКАТЫВАЕМЫХ транзакциях;
  - текстовый отчет сохраняется в %TEMP% и выводится в pyRevit.

Никаких записей в связанный файл и никаких автоматических сдвигов координат.
"""

import os
import io
import datetime
from collections import defaultdict
from pyrevit import revit, DB, forms, script

VERSION = u"2.1"
FEET_TO_M = 0.3048
LEVEL_TOLERANCE_FT = 4.0     # Только для диагностического сравнения абсолютных Z, НЕ фильтр этажа.
LEVEL_LOCAL_TOLERANCE_FT = 0.10  # 30.48 мм; для однозначного совпадения внутренних отметок уровней.
CROP_MARGIN_FT = 0.02
MAX_FAILURE_EXAMPLES = 12
MAX_DIAG_EXAMPLES = 8
MAX_PROBES = 4

doc = revit.doc
view = revit.active_view
output = script.get_output()


def as_text(value):
    try:
        return unicode(value)
    except Exception:
        try:
            return unicode(str(value), "utf-8", "replace")
        except Exception:
            return u"(не удается преобразовать сообщение)"


def elem_id(value):
    try:
        return value.IntegerValue
    except Exception:
        return -1


def meters(feet):
    return float(feet) * FEET_TO_M


def fmt_m(feet):
    if feet is None:
        return u"нет данных"
    return u"{0:.3f} м".format(meters(feet))


def abort(message):
    forms.alert(message, title=u"VK Tools — Марки помещений АР", warn_icon=True)
    script.exit()


def safe_room_no(room):
    try:
        return as_text(room.Number)
    except Exception:
        return u"?"


def safe_room_name(room):
    try:
        return as_text(room.get_Parameter(DB.BuiltInParameter.ROOM_NAME).AsString() or u"")
    except Exception:
        return u""


def room_phase_id(room):
    try:
        p = room.get_Parameter(DB.BuiltInParameter.ROOM_PHASE_ID)
        if p and p.HasValue:
            return p.AsElementId()
    except Exception:
        pass
    return None


def tag_type_label(tag_type):
    try:
        family = as_text(tag_type.FamilyName)
    except Exception:
        family = u"Марка помещения"
    try:
        type_name = as_text(DB.Element.Name.GetValue(tag_type))
    except Exception:
        type_name = as_text(elem_id(tag_type.Id))
    return u"{0} : {1} [ID {2}]".format(family, type_name, elem_id(tag_type.Id))


def view_phase_info():
    result = {"host_phase": None, "mapped_phase": None, "host_name": u"неизвестно",
              "mapped_name": u"неизвестно", "phase_map_error": None}
    try:
        p = view.get_Parameter(DB.BuiltInParameter.VIEW_PHASE)
        if p:
            result["host_phase"] = p.AsElementId()
            phase = doc.GetElement(result["host_phase"])
            if phase:
                result["host_name"] = as_text(phase.Name)
    except Exception as exc:
        result["phase_map_error"] = u"Стадия вида: {0}".format(as_text(exc))
    return result


def mapped_link_phase(link, link_doc, info):
    try:
        host_id = info["host_phase"]
        if host_id is None or elem_id(host_id) < 0:
            return
        link_type = doc.GetElement(link.GetTypeId())
        phase_map = link_type.GetPhaseMap()
        if phase_map.ContainsKey(host_id):
            link_phase_id = phase_map[host_id]
            info["mapped_phase"] = link_phase_id
            phase = link_doc.GetElement(link_phase_id)
            if phase:
                info["mapped_name"] = as_text(phase.Name)
        else:
            info["phase_map_error"] = u"Стадия вида отсутствует в сопоставлении стадий RVT-связи"
    except Exception as exc:
        info["phase_map_error"] = as_text(exc)


def linked_level_host_z(link_transform, link_level):
    # ProjectElevation: координата уровня относительно внутреннего начала модели.
    # Преобразуем точку уровня связи во ВНУТРЕННЮЮ систему координат ВК.
    z_link = link_level.ProjectElevation
    return link_transform.OfPoint(DB.XYZ(0.0, 0.0, z_link)).Z


def crop_contains(point_host):
    # Прямоугольная bounding-box обрезки, учитывает поворот CropBox.Transform.
    # Для сложной многоугольной обрезки это только предварительный фильтр.
    try:
        if not view.CropBoxActive:
            return True
        b = view.CropBox
        if b is None:
            return True
        p = b.Transform.Inverse.OfPoint(point_host)
        return (b.Min.X - CROP_MARGIN_FT <= p.X <= b.Max.X + CROP_MARGIN_FT
                and b.Min.Y - CROP_MARGIN_FT <= p.Y <= b.Max.Y + CROP_MARGIN_FT)
    except Exception:
        # Ошибки CropBox не должны скрывать все комнаты.
        return True


def get_existing_room_tags():
    result = set()
    errors = []
    try:
        coll = (DB.FilteredElementCollector(doc, view.Id)
                .OfCategory(DB.BuiltInCategory.OST_RoomTags)
                .WhereElementIsNotElementType())
        for tag in coll:
            try:
                rid = tag.TaggedRoomId
                li = elem_id(rid.LinkInstanceId)
                ri = elem_id(rid.LinkedElementId)
                if li >= 0 and ri >= 0:
                    result.add((li, ri))
            except Exception as exc:
                if len(errors) < 3:
                    errors.append(as_text(exc))
    except Exception as exc:
        errors.append(u"Сбор марок: {0}".format(as_text(exc)))
    return result, errors


def location_and_area(room):
    try:
        if room.Area <= 0.0:
            return None, u"площадь равна 0"
    except Exception as exc:
        return None, u"не удалось получить площадь: {0}".format(as_text(exc))
    try:
        loc = room.Location
        if loc is None or loc.Point is None:
            return None, u"нет точки размещения"
        return loc.Point, None
    except Exception as exc:
        return None, u"не удалось получить точку: {0}".format(as_text(exc))


def normalize_level_name(value):
    # Игнорируем пробелы/пунктуацию, но сохраняем цифры и русские буквы.
    text_value = as_text(value).lower()
    return u"".join([c for c in text_value if c.isalnum()])


def match_linked_levels(link_doc):
    """Выбирает этаж ПО УРОВНЮ, а не по общей Z-координате (важно при смещенной связи).

    Приоритеты: (1) точное имя, (2) нормализованное имя, (3) совпадение
    ProjectElevation без преобразования (только если однозначно).
    Никакого автоматического выбора ближайшего уровня при неоднозначности.
    """
    host_level = view.GenLevel
    name = as_text(host_level.Name)
    levels = list(DB.FilteredElementCollector(link_doc).OfClass(DB.Level))
    result = {"ids": set(), "names": [], "method": u"Не найдено соответствие",
              "warnings": [], "host_name": name, "host_z": host_level.ProjectElevation,
              "chosen_levels": [], "options_count": len(levels)}
    if not levels:
        result["warnings"].append(u"В связи не обнаружено ни одного уровня")
        return result
    exact = [lvl for lvl in levels if as_text(lvl.Name) == name]
    if len(exact) == 1:
        matches = exact
        method = u"Точное совпадение имени уровня"
    else:
        canon = normalize_level_name(name)
        normalized = [lvl for lvl in levels if normalize_level_name(lvl.Name) == canon]
        if len(normalized) == 1:
            matches = normalized
            method = u"Совпадение нормализованного имени уровня"
        else:
            local = [lvl for lvl in levels
                     if abs(float(lvl.ProjectElevation) - float(host_level.ProjectElevation)) <= LEVEL_LOCAL_TOLERANCE_FT]
            if len(local) == 1:
                matches = local
                method = u"Совпадение внутренних отметок уровней (не трансформированных)"
            else:
                matches = []
                method = u"Не удалось однозначно сопоставить уровни"
                if len(exact) > 1 or len(normalized) > 1 or len(local) > 1:
                    result["warnings"].append(u"Обнаружены несколько уровней-кандидатов — автоматический выбор запрещен")
                else:
                    result["warnings"].append(u"Не найден уровень по имени или локальной отметке; проверь выбранный этаж")
    result["method"] = method
    result["chosen_levels"] = matches
    result["ids"] = set([elem_id(lvl.Id) for lvl in matches])
    result["names"] = [as_text(lvl.Name) for lvl in matches]
    return result


def analyze_rooms(link, link_doc, existing, info, level_match):
    all_rows = []
    stats = defaultdict(int)
    link_to_host = link.GetTotalTransform()
    host_project_z = view.GenLevel.ProjectElevation
    host_elevation_z = view.GenLevel.Elevation
    mapped = info["mapped_phase"]
    level_cache = {}
    all_rooms = (DB.FilteredElementCollector(link_doc)
                 .OfCategory(DB.BuiltInCategory.OST_Rooms)
                 .WhereElementIsNotElementType())
    for room in all_rooms:
        stats["all"] += 1
        key = (elem_id(link.Id), elem_id(room.Id))
        row = {"room": room, "key": key, "id": elem_id(room.Id),
               "number": safe_room_no(room), "name": safe_room_name(room),
               "point": None, "point_host": None, "area_valid": False,
               "loc_error": None, "link_level_name": u"нет",
               "link_level_id": -1, "level_host_z": None,
               "level_delta": None, "point_delta": None,
               "old_level_delta": None, "level_ok": False, "height_level_near": False,
               "phase_ok": True, "room_phase_name": u"неизвестно",
               "crop_ok": False, "existing": key in existing,
               "ready": False, "analysis_error": None}
        if row["existing"]:
            stats["already"] += 1
        try:
            point, loc_error = location_and_area(room)
            row["loc_error"] = loc_error
            if point is None:
                stats["invalid_room"] += 1
                all_rows.append(row)
                continue
            row["area_valid"] = True
            row["point"] = point
            row["point_host"] = link_to_host.OfPoint(point)
            row["point_delta"] = row["point_host"].Z - host_project_z
            row["old_level_delta"] = row["point_host"].Z - host_elevation_z
            stats["valid_room"] += 1

            link_level_id = elem_id(room.LevelId)
            row["link_level_id"] = link_level_id
            if link_level_id not in level_cache:
                level_obj = link_doc.GetElement(room.LevelId)
                if level_obj is None:
                    level_cache[link_level_id] = (u"не найден", None)
                else:
                    try:
                        level_cache[link_level_id] = (
                            as_text(level_obj.Name), linked_level_host_z(link_to_host, level_obj))
                    except Exception:
                        level_cache[link_level_id] = (as_text(level_obj.Name), None)
            row["link_level_name"], row["level_host_z"] = level_cache[link_level_id]
            if row["level_host_z"] is not None:
                row["level_delta"] = row["level_host_z"] - host_project_z
                row["height_level_near"] = abs(row["level_delta"]) <= LEVEL_TOLERANCE_FT
                if row["height_level_near"]:
                    stats["height_level_near"] += 1
            # В v2.0 именно это место ошибочно отвергало 286 помещений 2-го этажа.
            # Теперь в проверке этажа используется ID сопоставленного уровня АР.
            # Фактическое Z после трансформации оставлено только для диагностики.
            row["level_ok"] = link_level_id in level_match["ids"]
            if row["level_ok"]:
                stats["level_ok"] += 1
            if abs(row["point_delta"]) <= LEVEL_TOLERANCE_FT:
                stats["point_z_near"] += 1
            if abs(row["old_level_delta"]) <= LEVEL_TOLERANCE_FT:
                stats["old_z_near"] += 1

            phase_id = room_phase_id(room)
            if phase_id is not None:
                phase = link_doc.GetElement(phase_id)
                if phase is not None:
                    row["room_phase_name"] = as_text(phase.Name)
            if mapped is not None and phase_id is not None:
                row["phase_ok"] = elem_id(mapped) == elem_id(phase_id)
            if row["phase_ok"]:
                stats["phase_ok"] += 1

            row["crop_ok"] = crop_contains(row["point_host"])
            if row["crop_ok"]:
                stats["crop_ok"] += 1
            if row["crop_ok"] and row["level_ok"]:
                stats["crop_and_level"] += 1
            if row["crop_ok"] and row["phase_ok"]:
                stats["crop_and_phase"] += 1
            if row["crop_ok"] and row["level_ok"] and row["phase_ok"]:
                stats["geometric_ready"] += 1

            row["ready"] = (row["level_ok"] and row["phase_ok"]
                            and row["crop_ok"] and not row["existing"])
            if row["ready"]:
                stats["candidates"] += 1
        except Exception as exc:
            row["analysis_error"] = as_text(exc)
            stats["analysis_errors"] += 1
        all_rows.append(row)
    return all_rows, stats, host_project_z, host_elevation_z


def create_one_tag(row, link, tag_type):
    ref = DB.LinkElementId(link.Id, row["room"].Id)
    point = row["point_host"]
    if point is None:
        raise Exception(u"Нет координат точки марки")
    tag = doc.Create.NewRoomTag(ref, DB.UV(point.X, point.Y), view.Id)
    if tag is None:
        raise Exception(u"NewRoomTag вернул None")
    if elem_id(tag.GetTypeId()) != elem_id(tag_type.Id):
        tag.ChangeTypeId(tag_type.Id)
    return tag


def run_normal_placement(rows, link, tag_type):
    created = 0
    failures = []
    fail_count = 0
    ready_rows = [r for r in rows if r["ready"]]
    if not ready_rows:
        return created, failures, fail_count
    tx = DB.Transaction(doc, u"VK Tools: марки помещений АР")
    started = False
    try:
        tx.Start()
        started = True
        for row in ready_rows:
            sub = DB.SubTransaction(doc)
            sub_started = False
            try:
                sub.Start()
                sub_started = True
                tag = create_one_tag(row, link, tag_type)
                # Привязка/состояние марки могут актуализироваться только после регенерации.
                doc.Regenerate()
                # Проверяем, что Revit действительно привязал марку к связи.
                actual = tag.TaggedRoomId
                if (elem_id(actual.LinkInstanceId) != elem_id(link.Id)
                        or elem_id(actual.LinkedElementId) != row["id"]):
                    raise Exception(u"Создана марка без ожидаемой ссылки на помещение")
                try:
                    if tag.IsOrphaned:
                        raise Exception(u"Марка создана, но Revit считает ее потерявшей связь")
                except AttributeError:
                    pass
                sub.Commit()
                sub_started = False
                created += 1
            except Exception as exc:
                fail_count += 1
                if sub_started:
                    try:
                        sub.RollBack()
                    except Exception:
                        pass
                if len(failures) < MAX_FAILURE_EXAMPLES:
                    failures.append(u"Комната {0} (ID {1}): {2}".format(
                        row["number"], row["id"], as_text(exc)))
        status = tx.Commit()
        started = False
        if status != DB.TransactionStatus.Committed:
            failures.append(u"Транзакция не завершилась подтверждением. Статус: {0}".format(as_text(status)))
            return 0, failures, fail_count + 1
    except Exception as exc:
        if started:
            try:
                tx.RollBack()
            except Exception:
                pass
        failures.append(u"Ошибка общей транзакции: {0}".format(as_text(exc)))
        return 0, failures, fail_count + 1
    return created, failures, fail_count


def probe_selection(rows):
    """Подбираем разные основания без изменения фильтров в основной расстановке."""
    groups = [
        (u"Прошло все фильтры", lambda r: r["ready"]),
        (u"В обрезке + нужный этаж (без фильтра стадий)",
         lambda r: r["area_valid"] and r["crop_ok"] and r["level_ok"] and not r["existing"]),
        (u"В обрезке (без ограничения этажа и стадии)",
         lambda r: r["area_valid"] and r["crop_ok"] and not r["existing"]),
        (u"Нужный этаж (без ограничения обрезки/стадии)",
         lambda r: r["area_valid"] and r["level_ok"] and not r["existing"]),
        (u"Любое размещенное помещение", lambda r: r["area_valid"] and not r["existing"])
    ]
    probes = []
    used = set()
    for label, predicate in groups:
        for row in rows:
            if row["id"] in used or row["point_host"] is None:
                continue
            if predicate(row):
                probes.append((label, row))
                used.add(row["id"])
                break
        if len(probes) >= MAX_PROBES:
            break
    return probes


def run_rollback_probes(probes, link, tag_type):
    """Фактический API-вызов с Regenerate; изменения гарантированно откатываются."""
    results = []
    if not probes:
        return results
    tx = DB.Transaction(doc, u"VK Tools: диагностика (откат)")
    started = False
    try:
        tx.Start()
        started = True
        for label, row in probes:
            sub = DB.SubTransaction(doc)
            sub_started = False
            result = {"label": label, "row": row, "success": False, "message": u""}
            try:
                sub.Start()
                sub_started = True
                tag = create_one_tag(row, link, tag_type)
                doc.Regenerate()
                tagged = tag.TaggedRoomId
                if (elem_id(tagged.LinkInstanceId) != elem_id(link.Id)
                        or elem_id(tagged.LinkedElementId) != row["id"]):
                    raise Exception(u"Ссылка марки не соответствует выбранному помещению")
                try:
                    if tag.IsOrphaned:
                        raise Exception(u"Revit создал марку, но пометил ее как потерявшую связь (IsOrphaned)")
                except AttributeError:
                    pass
                result["success"] = True
                result["message"] = u"NewRoomTag + ChangeTypeId + Regenerate прошли успешно"
            except Exception as exc:
                result["message"] = as_text(exc)
            finally:
                # Подтранзакция ВСЕГДА откатывается (в том числе при успехе).
                if sub_started:
                    try:
                        sub.RollBack()
                    except Exception as exc:
                        result["success"] = False
                        result["message"] += u"; ошибка отката: " + as_text(exc)
            results.append(result)
    except Exception as exc:
        results.append({"label": u"Начало диагностики", "row": None,
                        "success": False, "message": as_text(exc)})
    finally:
        if started:
            try:
                tx.RollBack()  # Общая транзакция также НЕ подтверждается.
            except Exception as exc:
                results.append({"label": u"Откат общей транзакции", "row": None,
                                "success": False, "message": as_text(exc)})
    return results


def get_visibility_notes(link):
    info = []
    for category, label in [(DB.BuiltInCategory.OST_RoomTags, u"Марки помещений"),
                            (DB.BuiltInCategory.OST_Rooms, u"Помещения")]:
        try:
            if view.GetCategoryHidden(DB.ElementId(category)):
                info.append(u"Категория '{0}' скрыта в активном виде".format(label))
        except Exception as exc:
            info.append(u"Не удалось проверить видимость категории '{0}': {1}".format(label, as_text(exc)))
    try:
        if link.IsHidden(view):
            info.append(u"Экземпляр связи скрыт на активном виде")
    except Exception:
        pass
    try:
        if elem_id(view.ViewTemplateId) >= 0:
            tmpl = doc.GetElement(view.ViewTemplateId)
            if tmpl:
                info.append(u"У вида назначен шаблон: {0} (ID {1})".format(as_text(tmpl.Name), elem_id(tmpl.Id)))
    except Exception:
        pass
    return info


def summarize_link_levels(rows, host_project_z):
    counts = defaultdict(int)
    data = {}
    for r in rows:
        if not r["area_valid"]:
            continue
        lid = r["link_level_id"]
        counts[lid] += 1
        data[lid] = (r["link_level_name"], r["level_host_z"])
    out = []
    for lid in counts:
        level_name, z = data[lid]
        delta = None if z is None else (z - host_project_z)
        out.append((lid, level_name, counts[lid], z, delta))
    out.sort(key=lambda item: abs(item[4]) if item[4] is not None else 1e20)
    return out


def fmt_row(row):
    return u"№ {0} (ID {1}), уровень '{2}', Δур={3}, Δточки={4}, обрезка={5}, стадия={6}, марка={7}".format(
        row["number"], row["id"], row["link_level_name"],
        fmt_m(row["level_delta"]), fmt_m(row["point_delta"]),
        u"да" if row["crop_ok"] else u"нет",
        u"да" if row["phase_ok"] else u"нет",
        u"есть" if row["existing"] else u"нет")


def file_report(lines):
    temp_dir = os.environ.get("TEMP") or os.environ.get("TMP")
    if not temp_dir or not os.path.isdir(temp_dir):
        return None, u"Нет доступного каталога TEMP"
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = u"VK_RoomTags_Diagnostic_{0}.txt".format(timestamp)
    path = os.path.join(temp_dir, filename)
    try:
        with io.open(path, "w", encoding="utf-8") as stream:
            stream.write(u"\n".join(lines) + u"\n")
        return path, None
    except Exception as exc:
        return None, as_text(exc)


def diagnose_zero(rows, stats, link, link_doc, phase_info,
                  host_project_z, host_elevation_z, normal_failures, chosen_type,
                  already_count, level_match):
    # Никаких подтверждений или новых элементов не требуется для этих проверок.
    probes = probe_selection(rows)
    probe_results = run_rollback_probes(probes, link, chosen_type)
    level_rows = summarize_link_levels(rows, host_project_z)
    info_lines = []

    def add(line=u""):
        info_lines.append(as_text(line))

    add(u"VK TOOLS — АВТОДИАГНОСТИКА НУЛЕВОГО РЕЗУЛЬТАТА (v{0})".format(VERSION))
    add(u"Вид: {0} [ID {1}]".format(view.Name, elem_id(view.Id)))
    add(u"Связь: {0} [экземпляр ID {1}]".format(link_doc.Title, elem_id(link.Id)))
    add(u"Тип марки: {0}".format(tag_type_label(chosen_type)))
    add(u"Уровень ВК: {0} | ProjectElevation={1} | Elevation={2}".format(
        view.GenLevel.Name, fmt_m(host_project_z), fmt_m(host_elevation_z)))
    add(u"Разница двух способов определения отметки уровня ВК: {0}".format(
        fmt_m(host_elevation_z - host_project_z)))
    add(u"Метод сопоставления этажа: {0}".format(level_match["method"]))
    add(u"Выбранные уровни АР: {0}".format(u", ".join(level_match["names"]) or u"НЕ НАЙДЕНЫ"))
    for warning in level_match["warnings"]:
        add(u"Предупреждение сопоставления: {0}".format(warning))
    add(u"Статус вида: {0}".format(phase_info["host_name"]))
    add(u"Соответствующая стадия АР: {0}".format(phase_info["mapped_name"]))
    if phase_info["phase_map_error"]:
        add(u"Ошибка карты стадий: {0}".format(phase_info["phase_map_error"]))
    add(u"Обрезка активна: {0}".format(u"да" if view.CropBoxActive else u"нет"))
    try:
        tx = link.GetTotalTransform()
        pos = tx.Origin
        add(u"Смещение начала связи в координатах ВК: X={0}, Y={1}, Z={2}".format(
            fmt_m(pos.X), fmt_m(pos.Y), fmt_m(pos.Z)))
    except Exception as exc:
        add(u"Не удалось получить трансформацию связи: {0}".format(as_text(exc)))

    add(u"")
    add(u"ПОИСК / ФИЛЬТРЫ (условия независимы, числа не складываются)")
    add(u"Всего Room в связи: {0}".format(stats["all"]))
    add(u"Размещены и Area > 0: {0}".format(stats["valid_room"]))
    add(u"Нет размещения/площади: {0}".format(stats["invalid_room"]))
    add(u"Совпадает этаж по сопоставленному ID УРОВНЯ АР: {0}".format(stats["level_ok"]))
    add(u"Близки отметки трансформированных уровней АР и ВК (диагностический тест): {0}".format(stats["height_level_near"]))
    add(u"Совпадает этаж по Z ТОЧКИ: {0}".format(stats["point_z_near"]))
    add(u"Совпадает этаж по СТАРОЙ ошибочной методике (Elevation): {0}".format(stats["old_z_near"]))
    add(u"Точка внутри прямоугольника обрезки: {0}".format(stats["crop_ok"]))
    add(u"Стадия совпадает либо не удалось ее проверить: {0}".format(stats["phase_ok"]))
    add(u"В обрезке И на нужном этаже: {0}".format(stats["crop_and_level"]))
    add(u"В обрезке И нужная стадия: {0}".format(stats["crop_and_phase"]))
    add(u"Прошли геометрию + стадию: {0}".format(stats["geometric_ready"]))
    add(u"Уже есть марка на этом виде в этом экземпляре связи: {0}".format(already_count))
    add(u"Новые кандидаты основной расстановки: {0}".format(stats["candidates"]))
    add(u"Ошибки чтения параметров: {0}".format(stats["analysis_errors"]))

    add(u"")
    add(u"БЛИЖАЙШИЕ УРОВНИ АР ПО ФАКТИЧЕСКОЙ ВЫСОТЕ В ВК")
    for lid, name, count, z, delta in level_rows[:12]:
        add(u"- {0} [ID {1}], помещений {2}, высота {3}, отклонение от уровня вида {4}".format(
            name, lid, count, fmt_m(z), fmt_m(delta)))

    add(u"")
    add(u"ПРОВЕРКА ВИДИМОСТИ")
    notes = get_visibility_notes(link)
    if notes:
        for note in notes:
            add(u"- " + note)
    else:
        add(u"- Явных признаков скрытых категорий или связи не обнаружено")

    add(u"")
    add(u"ПРИМЕРЫ РАЗМЕЩЕННЫХ ПОМЕЩЕНИЙ, БЛИЖАЙШИХ К НУЖНОМУ УРОВНЮ")
    valid_rows = [r for r in rows if r["area_valid"] and r["level_delta"] is not None]
    valid_rows.sort(key=lambda r: abs(r["level_delta"]))
    for row in valid_rows[:MAX_DIAG_EXAMPLES]:
        add(u"- " + fmt_row(row))
    if not valid_rows:
        add(u"- Нет пригодных помещений / отсутствуют данные об уровнях")

    if normal_failures:
        add(u"")
        add(u"ОШИБКИ ОБЫЧНОЙ РАССТАНОВКИ")
        for line in normal_failures:
            add(u"- " + line)

    add(u"")
    add(u"БЕЗОПАСНЫЕ ПРОБЫ REVIT API (все тестовые марки ОТКАЧЕНЫ)")
    if not probe_results:
        add(u"- Нет пригодных комнат без уже существующих марок для теста")
    for result in probe_results:
        row = result["row"]
        label = result["label"]
        sample = u"№ {0}, ID {1}".format(row["number"], row["id"]) if row else u"без комнаты"
        status = u"УСПЕХ" if result["success"] else u"ОШИБКА"
        add(u"- {0} [{1}] {2}: {3}".format(status, label, sample, result["message"]))

    add(u"")
    add(u"ПРЕДВАРИТЕЛЬНЫЙ ВЫВОД И СЛЕДУЮЩИЕ ДЕЙСТВИЯ")
    any_probe_success = any(r["success"] for r in probe_results)
    if stats["valid_room"] == 0:
        add(u"- В выбранном экземпляре связи нет размещенных Room с площадью > 0. "
            u"Проверь, та ли связь выбрана и содержатся ли там именно помещения второго этажа.")
    elif stats["candidates"] == 0 and stats["geometric_ready"] > 0 and stats["geometric_ready"] <= already_count:
        add(u"- Похоже, подходящие помещения уже промаркированы. Проверь видимость марок и дубль вида.")
    elif stats["level_ok"] == 0:
        add(u"- Нет помещений на сопоставленном этаже АР. "
            u"Проверь имя уровня, соответствие секции и Room.LevelId. "
            u"Не перемещай модель автоматически.")
    elif stats["crop_and_level"] == 0:
        add(u"- Уровни частично совпадают, но координаты XY этих помещений вне прямоугольника обрезки. "
            u"Проверь правильный экземпляр связи и область вида/секционный фрагмент.")
    elif stats["geometric_ready"] == 0 and stats["crop_and_level"] > 0:
        add(u"- Помещения найдены на нужном этаже внутри обрезки, но отфильтрованы стадией. "
            u"Проверь Сопоставление стадий в типе RVT-связи и стадию вида.")
    elif stats["candidates"] == 0 and already_count > 0:
        add(u"- Подходящие помещения уже имеют марки, новых нет. Сравни категории/видимость марок.")
    if stats["level_ok"] > 0 and stats["height_level_near"] == 0:
        add(u"- Сопоставленный этаж АР имеет смещение по фактическому Z, но совпадает по имени/локальной отметке. "
            u"Это уже НЕ блокирует массовую маркировку; после создания проверь видимость марок на виде. "
            u"Положение самой связи скрипт не меняет.")
    if abs(host_elevation_z - host_project_z) > 0.01:
        add(u"- Elevation и ProjectElevation отличаются. Это объясняет ошибки старого скрипта "
            u"при сравнении Z. В v2.0 используется ProjectElevation.")
    if any_probe_success:
        add(u"- Пробный NewRoomTag сработал: API может маркировать эту связь. "
            u"Если основной запуск создал 0, причина в фильтрах или обработке транзакции; "
            u"сравни успешную пробу с условиями в отчете.")
    elif probe_results:
        add(u"- Ни одна проба не смогла создать корректную связанную марку. "
            u"Точный текст ошибки API выше — главное для следующего исправления. "
            u"Проверь стадию, тип марки, доступность вида для изменений.")
    if stats["candidates"] > 0 and not normal_failures:
        add(u"- Кандидаты были, но нулевой результат не объяснен ошибками в логе. "
            u"Сохрани этот отчет для дальнейшего разбора.")
    if notes:
        add(u"- Проверь также видимость категорий и шаблон вида (см. раздел выше).")
    add(u"- Изменений в связанном файле НЕТ; все тестовые марки откатились.")

    report_path, report_error = file_report(info_lines)
    output.print_md(u"## VK Tools — диагностика (создано 0 марок)")
    for line in info_lines:
        if not line:
            output.print_md(u" ")
        else:
            # Вывод читаем и копируем, без вложенных HTML/зависимостей.
            output.print_md(line.replace(u"\\", u"\\\\"))
    if report_path:
        output.print_md(u"**Отчет TXT:** `{0}`".format(report_path))
    if report_error:
        output.print_md(u"**Не удалось сохранить TXT:** {0}".format(report_error))
    return report_path, probe_results, stats


# ========================= MAIN =========================
allowed = [DB.ViewType.FloorPlan, DB.ViewType.CeilingPlan, DB.ViewType.EngineeringPlan]
if not isinstance(view, DB.ViewPlan) or view.ViewType not in allowed:
    abort(u"Открой план этажа. Команда не работает на листе, 3D-виде и спецификации.")
if view.GenLevel is None:
    abort(u"Активный план не имеет связанного уровня.")

links = []
for instance in DB.FilteredElementCollector(doc).OfClass(DB.RevitLinkInstance):
    try:
        if instance.GetLinkDocument() is not None:
            links.append(instance)
    except Exception:
        pass
if not links:
    abort(u"Нет загруженных RVT-связей. Проверь Управление связями.")

link_options = {}
for instance in links:
    d = instance.GetLinkDocument()
    label = u"{0} [ID экземпляра {1}]".format(d.Title, elem_id(instance.Id))
    link_options[label] = instance
selection = forms.SelectFromList.show(
    sorted(link_options), title=u"АР: выбери экземпляр связи с помещениями",
    button_name=u"Далее", multiselect=False)
if not selection:
    script.exit()
link = link_options[selection]
link_doc = link.GetLinkDocument()

symbols = list(DB.FilteredElementCollector(doc)
               .OfCategory(DB.BuiltInCategory.OST_RoomTags)
               .OfClass(DB.FamilySymbol))
if not symbols:
    abort(u"В проект ВК не загружено ни одного типа семейства марок помещений.")
options = {}
for sym in symbols:
    options[tag_type_label(sym)] = sym
selected_type = forms.SelectFromList.show(
    sorted(options), title=u"Тип марки для помещений АР",
    button_name=u"Проверить и расставить", multiselect=False)
if not selected_type:
    script.exit()
tag_type = options[selected_type]

phase_info = view_phase_info()
mapped_link_phase(link, link_doc, phase_info)
level_match = match_linked_levels(link_doc)
existing, existing_errors = get_existing_room_tags()
rows, stats, host_project_z, host_elevation_z = analyze_rooms(
    link, link_doc, existing, phase_info, level_match)
ready = stats["candidates"]
normal_failures = []
normal_fail_count = 0
created = 0

if ready:
    if doc.IsReadOnly:
        normal_failures.append(u"Документ ВК открыт только для чтения (IsReadOnly=True)")
        normal_fail_count += 1
    else:
        confirmed = forms.alert(
            u"Вид: {0}\nСвязь: {1}\nНовые помещения: {2}\n"
            u"Уже промаркированы: {3}\n\nРасставить марки?\n"
            u"Уровни АР: {4}\nМетод: {5}\n"
            u"При нулевом результате будет запущена расширенная диагностика.".format(
                view.Name, link_doc.Title, ready, stats["already"],
                u", ".join(level_match["names"]), level_match["method"]),
            title=u"VK Tools — Марки помещений АР", yes=True, no=True)
        if not confirmed:
            script.exit()
        created, normal_failures, normal_fail_count = run_normal_placement(rows, link, tag_type)

output.print_md(u"## VK Tools — Марки помещений АР v{0}".format(VERSION))
output.print_md(u"**Вид:** {0}".format(view.Name))
output.print_md(u"**Связь:** {0} (ID {1})".format(link_doc.Title, elem_id(link.Id)))
output.print_md(u"**Найдено помещений:** {0}".format(stats["all"]))
output.print_md(u"**Кандидатов:** {0}".format(ready))
output.print_md(u"**Сопоставление этажа:** {0}".format(level_match["method"]))
output.print_md(u"**Уровни АР:** {0}".format(u", ".join(level_match["names"]) or u"не определены"))
if stats["level_ok"] > 0 and stats["height_level_near"] == 0:
    output.print_md(u"**Внимание:** уровень сопоставлен по имени или внутренней отметке, но фактическое Z связи отличается. Проверь видимость расставленных марок после запуска.")
output.print_md(u"**Уже маркированы на виде:** {0}".format(stats["already"]))
output.print_md(u"**Создано марок:** {0}".format(created))
output.print_md(u"**Ошибок создания:** {0}".format(normal_fail_count))
if normal_failures:
    output.print_md(u"**Первые ошибки расстановки:**")
    for line in normal_failures:
        output.print_md(u"- {0}".format(line))
if existing_errors:
    output.print_md(u"**Предупреждения при проверке существующих марок:**")
    for line in existing_errors:
        output.print_md(u"- {0}".format(line))

if created == 0:
    report_path, probes, diagnosed = diagnose_zero(
        rows, stats, link, link_doc, phase_info,
        host_project_z, host_elevation_z, normal_failures,
        tag_type, stats["already"], level_match)
    msg = (u"Создано 0 марок. Автодиагностика завершена.\n\n"
           u"Смотри подробный отчет в окне pyRevit.")
    if report_path:
        msg += u"\n\nTXT: " + report_path
    forms.alert(msg, title=u"VK Tools — Диагностика")
else:
    forms.alert(
        u"Готово.\nСоздано марок: {0}\nУже существовали: {1}\nОшибок: {2}\n\n"
        u"Если нужно, откати всю расстановку через Ctrl+Z.".format(
            created, stats["already"], normal_fail_count),
        title=u"VK Tools — Марки помещений АР")
