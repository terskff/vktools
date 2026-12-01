# -*- coding: utf-8 -*-
"""VK Tools | Пересечение осей: кратчайший перенос прямых MEP-осей.

Автор: Богдан Терсков.
Revit 2023 / pyRevit / IronPython 2.7.

Оси считаются бесконечными. Двигается только выбранный MEP-элемент;
Revit самостоятельно обрабатывает его обычные соединения и фитинги.
"""
from __future__ import division

from pyrevit import DB, revit, forms
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from Autodesk.Revit.Exceptions import OperationCanceledException

__title__ = u'Пересечение\nосей'
__author__ = u'Богдан Терсков'
TITLE = u'Пересечение осей'
MM = 1.0 / 304.8
MIN_MOVE = 0.1 * MM  # 0,1 мм: не создаём бессмысленных микросдвигов.
PARALLEL_EPS = 1.0e-12  # квадрат синуса угла между прямыми.


class StraightMEPFilter(ISelectionFilter):
    def AllowElement(self, element):
        try:
            return (isinstance(element, DB.MEPCurve)
                    and isinstance(element.Location, DB.LocationCurve)
                    and isinstance(element.Location.Curve, DB.Line))
        except Exception:
            return False

    def AllowReference(self, reference, point):
        return True


def axis(element):
    """Точка и единичное направление БЕСКОНЕЧНОЙ оси элемента."""
    line = element.Location.Curve
    a = line.GetEndPoint(0)
    direction = line.GetEndPoint(1).Subtract(a).Normalize()
    return a, direction


def shortest_shift(reference_point, reference_dir, moving_point, moving_dir):
    """Минимальный перенос оси 2 до пересечения с бесконечной осью 1.

    Для непараллельных прямых в 3D минимальное смещение направлено
    вдоль общей нормали (векторное произведение направлений).
    Для параллельных — от точки второй оси к проекции на первую.
    """
    normal = reference_dir.CrossProduct(moving_dir)
    normal_len_sq = normal.DotProduct(normal)
    between = moving_point.Subtract(reference_point)

    if normal_len_sq > PARALLEL_EPS:
        # Перенос строго по общей нормали: минимальный из всех переносов,
        # после которых бесконечные оси пересекаются.
        return normal.Multiply(-between.DotProduct(normal) / normal_len_sq)

    # Совпадающие/параллельные направления: кратчайший перпендикуляр.
    projection = reference_point.Add(
        reference_dir.Multiply(between.DotProduct(reference_dir)))
    return projection.Subtract(moving_point)


def main():
    doc = revit.doc
    uidoc = revit.uidoc
    if doc is None or uidoc is None:
        return

    while True:
        try:
            fixed_ref = uidoc.Selection.PickObject(
                ObjectType.Element, StraightMEPFilter(),
                u'1/2 — Выберите опорный MEP-элемент (он останется на месте)')
            moving_ref = uidoc.Selection.PickObject(
                ObjectType.Element, StraightMEPFilter(),
                u'2/2 — Выберите перемещаемый MEP-элемент')
        except OperationCanceledException:
            return

        if fixed_ref.ElementId == moving_ref.ElementId:
            forms.alert(u'Выберите два разных элемента.', title=TITLE)
            continue

        fixed = doc.GetElement(fixed_ref.ElementId)
        moving = doc.GetElement(moving_ref.ElementId)
        a, u = axis(fixed)
        c, v = axis(moving)
        shift = shortest_shift(a, u, c, v)

        if shift.GetLength() < MIN_MOVE:
            forms.alert(u'Оси уже пересекаются.', title=TITLE)
            continue

        try:
            # Единственное изменение модели. Revit сам перестраивает соединения,
            # если позволяет геометрия. Ничего дополнительно не отсоединяем.
            with revit.Transaction(u'ВК | Пересечение осей'):
                DB.ElementTransformUtils.MoveElement(doc, moving.Id, shift)
        except Exception as error:
            forms.alert(u'Не удалось переместить элемент:\n\n{}'.format(error),
                        title=TITLE)


main()
