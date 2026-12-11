# -*- coding: utf-8 -*-
"""Выбор коннекторов и транзакции команд ВК. Автор: Богдан Терсков."""
from __future__ import division

import math
from collections import deque

from Autodesk.Revit import DB
from Autodesk.Revit.DB.Plumbing import Pipe, PipingSystemType
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI import TaskDialog, TaskDialogCommonButtons, TaskDialogResult
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from System.Collections.Generic import List


DISTANCE_TOL = 0.00033  # около 0,1 мм
ANGLE_TOL = 1.e-8
PHYSICAL = (DB.ConnectorType.End, DB.ConnectorType.Curve, DB.ConnectorType.Physical)
ROUND = DB.ConnectorProfileType.Round
FLAT = (DB.ConnectorProfileType.Rectangular, DB.ConnectorProfileType.Oval)
CONNECT_TITLE = u'Соединить коннекторы'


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


def port_at(doc, owner_id, port_id, allow_missing=False):
    cm = manager(doc.GetElement(owner_id))
    port = cm.Lookup(port_id) if cm is not None else None
    if port is None and (cm is None or not allow_missing):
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


def verify_snapshot(doc, element_id, state, transform=None, expected_links=None, removed_curve_port=None):
    for port_id, frame, shape, dimensions, connected in state:
        port = port_at(doc, element_id, port_id, allow_missing=port_id == removed_curve_port)
        if port is None:
            continue
        current = port.CoordinateSystem
        origin = frame.Origin if transform is None else transform.OfPoint(frame.Origin)
        expected_axes = (frame.BasisX, frame.BasisY, frame.BasisZ)
        if transform is not None:
            expected_axes = tuple(transform.OfVector(vector) for vector in expected_axes)
        current_axes = (current.BasisX, current.BasisY, current.BasisZ)
        # Поперечные оси круглого сечения MEP-кривой не задают её ориентацию.
        if isinstance(port.Owner, DB.MEPCurve) and shape == ROUND:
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
            if edit is not None:
                apply(uidoc.Document, title, edit, failure_message)
        except OperationCanceledException:
            return
        except GeometryError as error:
            TaskDialog.Show(title, error.args[0])
        except Exception:
            TaskDialog.Show(title, failure_message)


def align_axis(current, target):
    cross = current.CrossProduct(target)
    dot = current.DotProduct(target)
    if cross.GetLength() > 1.e-9:
        return cross.Normalize(), math.atan2(cross.GetLength(), dot)
    if dot < 0:
        reference = DB.XYZ.BasisZ if abs(current.Z) < 0.9 else DB.XYZ.BasisX
        vertical_axis = reference.Subtract(current.Multiply(reference.DotProduct(current)))
        return vertical_axis.Normalize(), math.pi
    return None, 0.0


def profiles_match(fixed, moving):
    if axis(fixed).DotProduct(axis(moving)) > -1.0 + ANGLE_TOL:
        return False
    if fixed.Shape in FLAT:
        return abs(fixed.CoordinateSystem.BasisX.DotProduct(
            moving.CoordinateSystem.BasisX)) >= 1.0 - ANGLE_TOL
    return True


def free_port(view, element, point):
    candidates = [port for port in ports(element) if not port.IsConnected]
    if not candidates:
        raise GeometryError(u'У выбранного элемента нет свободных коннекторов.')
    return pick_port(view, candidates, point)


def moving_branch(moving, fixed, domain):
    """Вернуть ветку для переноса целиком, если она свободна от опор и ограничений."""
    pending = deque([moving])
    visited = {moving.Id.IntegerValue}
    branch = []
    while pending:
        element = pending.popleft()
        element_ports = ports(element)
        if not element_ports or element.Pinned or element.GroupId != DB.ElementId.InvalidElementId:
            return None
        branch.append(element)
        for port in element_ports:
            for other in links(port):
                neighbor = other.Owner
                if neighbor.Id == fixed.Id or port.Domain != domain or other.Domain != domain:
                    return None
                if neighbor.Id.IntegerValue not in visited:
                    visited.add(neighbor.Id.IntegerValue)
                    pending.append(neighbor)
    return branch


def connection_rotation(moving, fixed):
    rotation = DB.Transform.Identity
    steps = []
    if profiles_match(fixed, moving):
        return rotation, steps

    origin = moving.Origin
    target_axis = axis(fixed).Negate()
    direction, angle = align_axis(axis(moving), target_axis)
    if direction is not None:
        steps.append((direction, angle))
        rotation = DB.Transform.CreateRotationAtPoint(direction, angle, origin)

    if fixed.Shape in FLAT:
        start_x = rotation.OfVector(moving.CoordinateSystem.BasisX)
        end_x = fixed.CoordinateSystem.BasisX
        if start_x.DotProduct(end_x) < 0:
            end_x = end_x.Negate()
        roll = math.atan2(target_axis.DotProduct(start_x.CrossProduct(end_x)), start_x.DotProduct(end_x))
        if abs(roll) > 1.e-9:
            steps.append((target_axis, roll))
            correction = DB.Transform.CreateRotationAtPoint(target_axis, roll, origin)
            rotation = correction.Multiply(rotation)
    return rotation, steps


def changes_drainage_slope(doc, rotation, element):
    if not isinstance(element, Pipe) or not isinstance(element.Location, DB.LocationCurve):
        return False
    curve = element.Location.Curve
    if not isinstance(curve, DB.Line):
        return False
    direction = curve.Direction
    if abs(rotation.OfVector(direction).Z - direction.Z) <= 1.e-6:
        return False
    if 1.e-6 < abs(direction.Z) < 1.0 - 1.e-6:
        return True
    system_type = pipe_system_type(doc, element)
    return (isinstance(system_type, PipingSystemType)
            and system_type.SystemClassification == DB.MEPSystemClassification.Sanitary)


def confirm_slope_change():
    dialog = TaskDialog(CONNECT_TITLE)
    dialog.MainInstruction = u'Поворот изменит уклон трубы.'
    dialog.MainContent = u'Продолжить соединение с новым уклоном?'
    dialog.CommonButtons = TaskDialogCommonButtons.Yes | TaskDialogCommonButtons.No
    dialog.DefaultButton = TaskDialogResult.No
    return dialog.Show() == TaskDialogResult.Yes


def joined_to(anchor, outgoing):
    """Проверить прямой стык или фитинг, который создал Revit между концами."""
    if outgoing.IsConnectedTo(anchor):
        if (link_keys(outgoing) == {(anchor.Owner.Id.IntegerValue, anchor.Id)}
                and anchor.Origin.DistanceTo(outgoing.Origin) <= DISTANCE_TOL
                and profiles_match(anchor, outgoing)):
            return {(outgoing.Owner.Id.IntegerValue, outgoing.Id)}
    else:
        anchor_peers, outgoing_peers = links(anchor), links(outgoing)
        if len(anchor_peers) == len(outgoing_peers) == 1:
            fitting = anchor_peers[0].Owner
            if (isinstance(fitting, DB.FamilyInstance) and fitting.Id == outgoing_peers[0].Owner.Id
                    and anchor_peers[0].Id != outgoing_peers[0].Id):
                pair = {(anchor.Owner.Id.IntegerValue, anchor.Id), (outgoing.Owner.Id.IntegerValue, outgoing.Id)}
                if set().union(*(link_keys(port) for port in ports(fitting))) == pair:
                    return {(fitting.Id.IntegerValue, anchor_peers[0].Id)}
    raise GeometryError(u'Revit не соединил выбранные коннекторы.')


def prepare_connect(uidoc):
    doc = uidoc.Document
    moving, moving_point = pick(uidoc, u'Выберите перемещаемый элемент возле свободного коннектора')
    moving_port = free_port(doc.ActiveView, moving, moving_point)
    fixed, fixed_point = pick(uidoc, u'Выберите опорный элемент возле свободного коннектора',
                              lambda element: element.Id != moving.Id and ports(element))
    fixed_port = free_port(doc.ActiveView, fixed, fixed_point)
    if moving_port.Domain != fixed_port.Domain:
        raise GeometryError(u'Коннекторы относятся к разным инженерным дисциплинам.')
    if (moving_port.Shape != fixed_port.Shape or not sizes(moving_port)
            or not same_sizes(sizes(moving_port), sizes(fixed_port))):
        raise GeometryError(u'Форма или размеры коннекторов не совпадают.')

    moving_id, fixed_id = moving.Id, fixed.Id
    outgoing_id, target_id = moving_port.Id, fixed_port.Id
    must_move = fixed_port.Origin.DistanceTo(moving_port.Origin) > DISTANCE_TOL
    rotation, steps = connection_rotation(moving_port, fixed_port)
    move_set = [moving]
    checked = {moving_id: moving}
    if must_move or steps:
        if moving.Pinned or moving.GroupId != DB.ElementId.InvalidElementId:
            raise GeometryError(u'Выбранный для переноса элемент закреплён или входит в группу Revit.')
        branch = moving_branch(moving, fixed, moving_port.Domain)
        if branch is not None:
            move_set = branch
            checked = {element.Id: element for element in branch}
        else:
            # Перенос одного элемента позволяет Revit подогнать соседние трубы и фитинги.
            for port in ports(moving):
                for other in links(port):
                    checked[other.Owner.Id] = other.Owner
    if steps and any(changes_drainage_slope(doc, rotation, element) for element in move_set):
        if not confirm_slope_change():
            return None

    fixed_state = snapshot(fixed)
    old_links = []
    for element_id, element in checked.items():
        if element_id != fixed_id:
            for port in ports(element):
                refs = link_keys(port)
                if refs:
                    old_links.append((element_id, port.Id, refs))
    ids = List[DB.ElementId]()
    for element in move_set:
        ids.Add(element.Id)

    def edit():
        for direction, angle in steps:
            pivot = port_at(doc, moving_id, outgoing_id).Origin
            line = DB.Line.CreateBound(pivot, pivot.Add(direction))
            DB.ElementTransformUtils.RotateElements(doc, ids, line, angle)
            doc.Regenerate()

        anchor = port_at(doc, fixed_id, target_id)
        outgoing = port_at(doc, moving_id, outgoing_id)
        shift = anchor.Origin.Subtract(outgoing.Origin)
        if shift.GetLength() > DISTANCE_TOL:
            DB.ElementTransformUtils.MoveElements(doc, ids, shift)
            doc.Regenerate()
            anchor = port_at(doc, fixed_id, target_id)
            outgoing = port_at(doc, moving_id, outgoing_id)
        if anchor.IsConnected or outgoing.IsConnected:
            joined_to(anchor, outgoing)
        else:
            if (anchor.Origin.DistanceTo(outgoing.Origin) > DISTANCE_TOL
                    or not profiles_match(anchor, outgoing)):
                raise GeometryError(u'Revit не смог совместить выбранные коннекторы с учётом геометрии трассы.')
            outgoing.ConnectTo(anchor)

        def verify():
            anchor = port_at(doc, fixed_id, target_id)
            outgoing = port_at(doc, moving_id, outgoing_id)
            new_anchor_link = joined_to(anchor, outgoing)
            verify_snapshot(doc, fixed_id, fixed_state, expected_links=lambda index, refs:
                            refs | new_anchor_link if index == target_id else refs)
            for element_id, port_id, refs in old_links:
                if link_keys(port_at(doc, element_id, port_id)) != refs:
                    raise GeometryError(u'Revit изменил существующий стык элемента {}.'.format(element_id.IntegerValue))
        return verify
    return edit
