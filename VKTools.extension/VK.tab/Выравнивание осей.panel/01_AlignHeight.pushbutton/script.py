# -*- coding: utf-8 -*-
"""Богдан VK Tools 2.0 | Выравнивание труб по высоте.

Для труб, пересекающихся на плане (XY), сдвигает вторую трубу по Z
так, чтобы оси совпали по высоте В ТОЧКЕ пересечения, включая уклоны.
Для прочих случаев сохраняет прежнюю логику отметок середин осей.
Revit 2023 + pyRevit 4.8 (IronPython 2.7).
"""
from __future__ import division

from pyrevit import DB, revit, forms
from Autodesk.Revit.DB.Plumbing import Pipe
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from Autodesk.Revit.Exceptions import OperationCanceledException


TITLE = u'ВК | Выравнивание по высоте'
FT_PER_MM = 1.0 / 304.8
ZERO_TOL = 0.1 * FT_PER_MM
HEIGHT_TOL = 1.0 * FT_PER_MM
POINT_TOL = 1.0 * FT_PER_MM


class OnlyPipes(ISelectionFilter):
    def AllowElement(self, element):
        return isinstance(element, Pipe)

    def AllowReference(self, reference, point):
        return True


class CancelErrors(DB.IFailuresPreprocessor):
    def PreprocessFailures(self, accessor):
        for failure in accessor.GetFailureMessages():
            if failure.GetSeverity() == DB.FailureSeverity.Error:
                return DB.FailureProcessingResult.ProceedWithRollBack
        return DB.FailureProcessingResult.Continue


def ends(pipe):
    location = pipe.Location
    if not isinstance(location, DB.LocationCurve):
        raise ValueError(u'Не удалось получить ось трубы.')
    curve = location.Curve
    if not isinstance(curve, DB.Line) or not curve.IsBound:
        raise ValueError(u'Поддерживаются только прямые трубы.')
    return curve.GetEndPoint(0), curve.GetEndPoint(1)


def middle_z(pair):
    return (pair[0].Z + pair[1].Z) * 0.5


def height_gap(reference, target):
    """Разница отметок осей в пересечении XY (если оно на обеих трубах).

    Для параллельных на плане или непересекающихся отрезков —
    прежнее правило: разница Z средних точек труб.
    Отрезки в XY задаются параметрами [0,1]; их Z линейно зависит от t.
    """
    a, b = reference
    c, d = target
    ux, uy = b.X - a.X, b.Y - a.Y
    vx, vy = d.X - c.X, d.Y - c.Y
    size_u = (ux * ux + uy * uy) ** 0.5
    size_v = (vx * vx + vy * vy) ** 0.5
    if size_u < 1.0e-9 or size_v < 1.0e-9:
        return middle_z(reference) - middle_z(target), False

    det = ux * vy - uy * vx
    if abs(det) <= 1.0e-10 * size_u * size_v:
        return middle_z(reference) - middle_z(target), False

    dx, dy = c.X - a.X, c.Y - a.Y
    t = (dx * vy - dy * vx) / det
    u = (dx * uy - dy * ux) / det
    # Реальные проекции двух труб должны пересечься, а не только их
    # продолжения где-то далеко: иначе сохраняем прежнее поведение.
    if (t < -1.0e-6 or t > 1.0 + 1.0e-6 or
            u < -1.0e-6 or u > 1.0 + 1.0e-6):
        return middle_z(reference) - middle_z(target), False

    reference_z = a.Z + t * (b.Z - a.Z)
    target_z = c.Z + u * (d.Z - c.Z)
    return reference_z - target_z, True


def endpoints_unchanged(before, after, tolerance):
    return (before[0].DistanceTo(after[0]) <= tolerance and
            before[1].DistanceTo(after[1]) <= tolerance)


def make_shift(pair, delta):
    vector = DB.XYZ(0.0, 0.0, delta)
    return vector, (pair[0].Add(vector), pair[1].Add(vector))


def get_pipe(uidoc, doc, hint):
    try:
        picked = uidoc.Selection.PickObject(ObjectType.Element, OnlyPipes(), hint)
        return doc.GetElement(picked.ElementId)
    except OperationCanceledException:
        return None


def attempt(doc, reference_id, target_id, old_ref, old_target, delta, style):
    """One isolated strategy. Rollback includes changes to adjacent fittings."""
    group = DB.TransactionGroup(doc, u'ВК | Выравнивание отметки Z')
    group.Start()
    group_open = True
    try:
        tx = DB.Transaction(doc, u'ВК | Сдвиг трубы только по Z')
        tx.Start()
        tx_open = True
        try:
            moving = doc.GetElement(target_id)
            shift, wanted_ends = make_shift(old_target, delta)
            if style == 'move':
                DB.ElementTransformUtils.MoveElement(doc, target_id, shift)
            elif style == 'curve':
                moving.Location.Curve = DB.Line.CreateBound(wanted_ends[0], wanted_ends[1])
            else:
                raise ValueError(u'Неизвестный метод перемещения.')
            doc.Regenerate()

            ref_now = ends(doc.GetElement(reference_id))
            moved_now = ends(doc.GetElement(target_id))
            if not endpoints_unchanged(old_ref, ref_now, POINT_TOL):
                raise ValueError(u'Revit попытался изменить опорную трубу.')
            if abs(height_gap(ref_now, moved_now)[0]) > HEIGHT_TOL:
                raise ValueError(u'Не удалось совместить оси труб по высоте.')
            # The command MUST be vertical-only. Revit is allowed to adjust the
            # ends for connectors but cannot relocate the pipe in plan.
            old_xy = ((old_target[0].X + old_target[1].X) / 2.0,
                      (old_target[0].Y + old_target[1].Y) / 2.0)
            new_xy = ((moved_now[0].X + moved_now[1].X) / 2.0,
                      (moved_now[0].Y + moved_now[1].Y) / 2.0)
            drift_xy = ((old_xy[0]-new_xy[0])**2 +
                        (old_xy[1]-new_xy[1])**2)**0.5
            if drift_xy > POINT_TOL:
                raise ValueError(u'Revit сдвинул трубу в плане, а нужен только Z.')

            options = tx.GetFailureHandlingOptions()
            preprocessor = CancelErrors()
            options.SetFailuresPreprocessor(preprocessor)
            options.SetClearAfterRollback(True)
            tx.SetFailureHandlingOptions(options)
            result = tx.Commit()
            tx_open = False
            if result != DB.TransactionStatus.Committed:
                raise ValueError(u'Revit не подтвердил операцию (ошибка соединений).')
        except Exception:
            if tx_open:
                try:
                    tx.RollBack()
                except Exception:
                    pass
            raise

        if not endpoints_unchanged(old_ref, ends(doc.GetElement(reference_id)), POINT_TOL):
            raise ValueError(u'После подтверждения Revit сдвинул опорную трубу.')
        if abs(height_gap(ends(doc.GetElement(reference_id)),
                          ends(doc.GetElement(target_id)))[0]) > HEIGHT_TOL:
            raise ValueError(u'После подтверждения отметки осей не совпадают.')

        status = group.Assimilate()
        group_open = False
        if status != DB.TransactionStatus.Committed:
            raise ValueError(u'Не удалось сохранить перемещение.')
        return True, u''
    except Exception as ex:
        if group_open:
            try:
                group.RollBack()
            except Exception:
                pass
        return False, u'{}'.format(ex)


def align(doc, reference, moving):
    if reference.Id == moving.Id:
        raise ValueError(u'Выбрана одна и та же труба два раза.')
    if doc.IsReadOnly:
        raise ValueError(u'Документ доступен только для чтения.')
    if moving.Pinned:
        raise ValueError(u'Снимите закрепление (Pinned) со второй трубы.')
    if moving.GroupId != DB.ElementId.InvalidElementId:
        raise ValueError(u'Вторая труба находится в группе Revit.')
    if isinstance(moving.Location, DB.LocationCurve) and moving.Location.IsReadOnly:
        raise ValueError(u'Ось второй трубы недоступна для изменения.')

    ref_before = ends(reference)
    moving_before = ends(moving)
    delta, crossing = height_gap(ref_before, moving_before)
    if abs(delta) < ZERO_TOL:
        forms.alert(u'Оси уже совпадают по высоте в точке пересечения.' if crossing
                    else u'Отметки середин осей уже совпадают.', title=TITLE)
        return

    reasons = []
    for mode, title in [('move', u'Перемещение Revit'),
                        ('curve', u'Установка оси со сдвигом по Z')]:
        success, reason = attempt(doc, reference.Id, moving.Id,
                                  ref_before, moving_before, delta, mode)
        if success:
            return
        reasons.append(u'{}: {}'.format(title, reason))

    raise ValueError(u'Не получилось поднять/опустить трубу с текущими '
                     u'подключениями. Обе попытки отменены.\n\n' +
                     u'\n'.join(reasons))


def main():
    doc = revit.doc
    uidoc = revit.uidoc
    if doc is None or uidoc is None:
        forms.alert(u'Сначала откройте проект Revit.', title=TITLE)
        return
    while True:
        first = get_pipe(uidoc, doc, u'1/2 Выберите опорную трубу (её отметка останется без изменения); Esc — выход')
        if first is None:
            return
        second = get_pipe(uidoc, doc, u'2/2 Выберите трубу для выравнивания по Z; Esc — выход')
        if second is None:
            return
        try:
            align(doc, first, second)
        except Exception as error:
            forms.alert(u'Изменения не сохранены.\n\n{}'.format(error), title=TITLE)


if __name__ == '__main__':
    main()
