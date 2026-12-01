# -*- coding: utf-8 -*-
"""Выбор коннекторов и транзакции команд ВК. Автор: Богдан Терсков."""
from __future__ import division

import math

from Autodesk.Revit import DB
from Autodesk.Revit.DB.Plumbing import Pipe, PipingSystemType
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI import TaskDialog
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType


DISTANCE_TOL = 0.00033  # около 0,1 мм
ANGLE_TOL = 1.e-8
PHYSICAL = (DB.ConnectorType.End, DB.ConnectorType.Curve, DB.ConnectorType.Physical)
ROUND = DB.ConnectorProfileType.Round
FLAT = (DB.ConnectorProfileType.Rectangular, DB.ConnectorProfileType.Oval)


class GeometryError(Exception):
    pass


def manager(element):
    if isinstance(element, DB.MEPCurve):
        return element.ConnectorManager
    if isinstance(element, DB.FamilyInstance) and element.MEPModel is not None:
        return element.MEPModel.ConnectorManager
    return None


def ports(element):
    cm = manager(element)
    return [port for port in cm.Connectors if port.ConnectorType in PHYSICAL] if cm is not None else []


def pipe_ends(element):
    return [port for port in ports(element)
            if port.Domain == DB.Domain.DomainPiping and port.ConnectorType == DB.ConnectorType.End]


def pipe_system_type(doc, pipe):
    parameter = pipe.get_Parameter(DB.BuiltInParameter.RBS_PIPING_SYSTEM_TYPE_PARAM)
    if parameter is not None:
        system_type = doc.GetElement(parameter.AsElementId())
        if isinstance(system_type, PipingSystemType):
            return system_type
    system = pipe.MEPSystem
    return doc.GetElement(system.GetTypeId()) if system is not None else None


def level_id(doc, element, point):
    if isinstance(element, Pipe) and element.ReferenceLevel is not None:
        return element.ReferenceLevel.Id
    if isinstance(doc.GetElement(element.LevelId), DB.Level):
        return element.LevelId
    level = doc.ActiveView.GenLevel
    if level is None:
        levels = list(DB.FilteredElementCollector(doc).OfClass(DB.Level))
        if not levels:
            raise GeometryError(u'В проекте нет уровня для создания трубы.')
        level = min(levels, key=lambda candidate: abs(candidate.ProjectElevation - point.Z))
    return level.Id


def create_pipe(doc, system_id, type_id, base_level_id, start, end, diameter):
    pipe = Pipe.Create(doc, system_id, type_id, base_level_id, start, end)
    parameter = pipe.get_Parameter(DB.BuiltInParameter.RBS_PIPE_DIAMETER_PARAM)
    if abs(parameter.AsDouble() - diameter) > 1.e-9 and not parameter.Set(diameter):
        raise GeometryError(u'Тип трубы не поддерживает диаметр коннектора.')
    doc.Regenerate()
    if abs(pipe.Diameter - diameter) > 1.e-9:
        raise GeometryError(u'Тип трубы не поддерживает диаметр коннектора.')
    return pipe


def port_at(doc, owner_id, port_id):
    cm = manager(doc.GetElement(owner_id))
    port = cm.Lookup(port_id) if cm is not None else None
    if port is None:
        raise GeometryError(u'Не удалось повторно найти коннектор.')
    return port


def links(port):
    if not port.IsConnected:
        return []
    return [other for other in port.AllRefs if other.ConnectorType in PHYSICAL
            and other.Owner.Id != port.Owner.Id and port.IsConnectedTo(other)]


def link_keys(port):
    return set((other.Owner.Id.IntegerValue, other.Id) for other in links(port))


def axis(port):
    return port.CoordinateSystem.BasisZ.Normalize()


def sizes(port):
    if port.Shape == ROUND:
        return (port.Radius,)
    if port.Shape in FLAT:
        return (port.Width, port.Height)
    return ()


def same_sizes(first, second):
    return len(first) == len(second) and all(abs(a - b) <= DISTANCE_TOL
                                             for a, b in zip(first, second))


def snapshot(element, skip_id=None):
    return [(port.Id, port.CoordinateSystem, port.Shape, sizes(port), link_keys(port))
            for port in ports(element) if port.Id != skip_id]


def verify_snapshot(doc, element_id, state, transform=None, expected_links=None):
    for port_id, frame, shape, dimensions, connected in state:
        port = port_at(doc, element_id, port_id)
        current = port.CoordinateSystem
        origin = frame.Origin if transform is None else transform.OfPoint(frame.Origin)
        expected_axes = (frame.BasisX, frame.BasisY, frame.BasisZ)
        if transform is not None:
            expected_axes = tuple(transform.OfVector(vector) for vector in expected_axes)
        current_axes = (current.BasisX, current.BasisY, current.BasisZ)
        # Revit может пересчитать поперечные оси круглого конца прямой трубы.
        if isinstance(port.Owner, Pipe):
            expected_axes, current_axes = expected_axes[-1:], current_axes[-1:]
        if (current.Origin.DistanceTo(origin) > DISTANCE_TOL
                or any(a.DotProduct(b) < 1.0 - ANGLE_TOL
                       for a, b in zip(current_axes, expected_axes))
                or port.Shape != shape or not same_sizes(sizes(port), dimensions)):
            raise GeometryError(u'Revit изменил положение, ориентацию или размеры элемента.')
        if expected_links is not None:
            connected = expected_links(port_id, connected)
        if link_keys(port) != connected:
            raise GeometryError(u'Revit изменил существующие подключения элемента.')


class SelectionFilter(ISelectionFilter):
    def __init__(self, eligible):
        self.eligible = eligible

    def AllowElement(self, element):
        return bool(self.eligible(element))

    def AllowReference(self, reference, position):
        return True


def pick(uidoc, prompt, eligible=ports):
    reference = uidoc.Selection.PickObject(ObjectType.Element, SelectionFilter(eligible), prompt)
    return uidoc.Document.GetElement(reference.ElementId), reference.GlobalPoint


def pick_port(view, candidates, point):
    if not candidates:
        raise GeometryError(u'У элемента нет подходящих коннекторов.')
    if len(candidates) == 1:
        return candidates[0]
    if point is None:
        raise GeometryError(u'Укажите точку возле нужного коннектора.')

    def distance(port):
        offset = port.Origin.Subtract(point)
        if isinstance(view, DB.ViewPlan):
            return math.hypot(offset.X, offset.Y)
        return offset.GetLength()

    ordered = sorted(candidates, key=distance)
    if distance(ordered[1]) - distance(ordered[0]) <= DISTANCE_TOL:
        raise GeometryError(u'Коннекторы не различаются в этой точке. Выберите конец на другом виде.')
    return ordered[0]


class RollBackErrors(DB.IFailuresPreprocessor):
    def PreprocessFailures(self, accessor):
        for failure in accessor.GetFailureMessages():
            if failure.GetSeverity() != DB.FailureSeverity.Warning:
                return DB.FailureProcessingResult.ProceedWithRollBack
        return DB.FailureProcessingResult.Continue


def apply(doc, title, edit, failure_message):
    # Группа позволяет откатить правки и после автоматической подгонки Revit при Commit.
    with DB.TransactionGroup(doc, title) as group:
        if group.Start() != DB.TransactionStatus.Started:
            raise GeometryError(u'Не удалось начать операцию в документе.')
        try:
            with DB.Transaction(doc, title) as transaction:
                if transaction.Start() != DB.TransactionStatus.Started:
                    raise GeometryError(u'Не удалось открыть транзакцию.')
                try:
                    failures = RollBackErrors()
                    options = transaction.GetFailureHandlingOptions()
                    options.SetFailuresPreprocessor(failures)
                    options.SetClearAfterRollback(True)
                    options.SetForcedModalHandling(True)
                    transaction.SetFailureHandlingOptions(options)
                    verify = edit()
                    if transaction.Commit() != DB.TransactionStatus.Committed:
                        raise GeometryError(failure_message)
                finally:
                    if transaction.GetStatus() == DB.TransactionStatus.Started:
                        transaction.RollBack()
            verify()
            if group.Assimilate() != DB.TransactionStatus.Committed:
                raise GeometryError(u'Не удалось сохранить изменения.')
        finally:
            if group.GetStatus() == DB.TransactionStatus.Started:
                group.RollBack()


def repeat(uidoc, title, prepare, failure_message):
    while True:
        try:
            edit = prepare()
            apply(uidoc.Document, title, edit, failure_message)
        except OperationCanceledException:
            return
        except GeometryError as error:
            TaskDialog.Show(title, error.args[0])
        except Exception:
            TaskDialog.Show(title, failure_message)


def turn(doc, element_id, origin, direction, angle):
    line = DB.Line.CreateBound(origin, origin.Add(direction))
    DB.ElementTransformUtils.RotateElement(doc, element_id, line, angle)
    return DB.Transform.CreateRotationAtPoint(direction, angle, origin)


def align_axis(current, target):
    cross = current.CrossProduct(target)
    dot = current.DotProduct(target)
    if cross.GetLength() > 1.e-9:
        return cross.Normalize(), math.atan2(cross.GetLength(), dot)
    if dot < 0:
        reference = DB.XYZ.BasisZ if abs(current.Z) < 0.9 else DB.XYZ.BasisX
        return current.CrossProduct(reference).Normalize(), math.pi
    return None, 0.0


def profiles_match(fixed, moving):
    if axis(fixed).DotProduct(axis(moving)) > -1.0 + ANGLE_TOL:
        return False
    if fixed.Shape in FLAT:
        return abs(fixed.CoordinateSystem.BasisX.DotProduct(
            moving.CoordinateSystem.BasisX)) >= 1.0 - ANGLE_TOL
    return True


def prepare_move(uidoc, align):
    doc = uidoc.Document
    fixed, fixed_point = pick(uidoc, u'Выберите опорный элемент возле нужного коннектора')
    moving, moving_point = pick(uidoc, u'Выберите перемещаемый элемент возле нужного коннектора',
                                lambda element: element.Id != fixed.Id and ports(element))
    first = pick_port(doc.ActiveView, ports(fixed), fixed_point)
    second = pick_port(doc.ActiveView, ports(moving), moving_point)
    if first.IsConnected or second.IsConnected:
        raise GeometryError(u'Выбранный коннектор уже подключён. Укажите свободный конец.')
    if first.Domain != second.Domain:
        raise GeometryError(u'Коннекторы относятся к разным инженерным дисциплинам.')
    if (first.Shape != second.Shape or not sizes(first)
            or not same_sizes(sizes(first), sizes(second))):
        raise GeometryError(u'Форма или размеры коннекторов не совпадают.')
    if not align and not profiles_match(first, second):
        raise GeometryError(u'Коннекторы направлены по-разному. Используйте «Переместить и выровнять».')

    fixed_id, moving_id = fixed.Id, moving.Id
    first_id, second_id = first.Id, second.Id
    target, origin = first.Origin, second.Origin
    must_move = target.DistanceTo(origin) > DISTANCE_TOL
    must_turn = align and not profiles_match(first, second)
    if must_move or must_turn:
        if moving.Pinned:
            raise GeometryError(u'Перемещаемый элемент закреплён.')
        if any(port.IsConnected for port in ports(moving)):
            raise GeometryError(u'Перемещаемый элемент связан с сетью. Сначала разъедините его.')
    fixed_state = snapshot(fixed)
    moving_state = snapshot(moving)
    first_frame, second_frame = first.CoordinateSystem, second.CoordinateSystem
    shape = first.Shape

    def edit():
        transform = DB.Transform.Identity
        if must_turn:
            target_axis = first_frame.BasisZ.Normalize().Negate()
            direction, angle = align_axis(second_frame.BasisZ.Normalize(), target_axis)
            if direction is not None:
                transform = turn(doc, moving_id, origin, direction, angle)
            if shape in FLAT:
                start_x = transform.OfVector(second_frame.BasisX)
                end_x = first_frame.BasisX
                if start_x.DotProduct(end_x) < 0:
                    end_x = end_x.Negate()
                roll = math.atan2(target_axis.DotProduct(start_x.CrossProduct(end_x)),
                                  start_x.DotProduct(end_x))
                if abs(roll) > 1.e-9:
                    transform = turn(doc, moving_id, origin, target_axis, roll).Multiply(transform)
        if must_move:
            offset = target.Subtract(origin)
            DB.ElementTransformUtils.MoveElement(doc, moving_id, offset)
            transform = DB.Transform.CreateTranslation(offset).Multiply(transform)
        doc.Regenerate()
        fixed_port = port_at(doc, fixed_id, first_id)
        moving_port = port_at(doc, moving_id, second_id)
        if (fixed_port.Origin.DistanceTo(moving_port.Origin) > DISTANCE_TOL
                or not profiles_match(fixed_port, moving_port)):
            raise GeometryError(u'Ограничения модели помешали совместить коннекторы.')
        fixed_port.ConnectTo(moving_port)

        def verify():
            fixed_port = port_at(doc, fixed_id, first_id)
            moving_port = port_at(doc, moving_id, second_id)
            if not fixed_port.IsConnectedTo(moving_port):
                raise GeometryError(u'Revit не смог напрямую соединить коннекторы.')
            fixed_link = {(moving_id.IntegerValue, second_id)}
            moving_link = {(fixed_id.IntegerValue, first_id)}
            verify_snapshot(doc, fixed_id, fixed_state, expected_links=lambda index, refs:
                            refs | fixed_link if index == first_id else refs)
            verify_snapshot(doc, moving_id, moving_state, transform, lambda index, refs:
                            refs | moving_link if index == second_id else refs)
        return verify
    return edit
