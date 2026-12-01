# -*- coding: utf-8 -*-
"""VK Tools | Выравнивание трубы вертикально. Автор: Богдан Терсков."""

import math
from collections import namedtuple

from Autodesk.Revit import DB
from Autodesk.Revit.DB.Mechanical import MechanicalFitting
from Autodesk.Revit.DB.Plumbing import Pipe
from Autodesk.Revit.Exceptions import OperationCanceledException, RegenerationFailedException
from Autodesk.Revit.UI import TaskDialog
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType

TITLE = u'ВК | Выравнивание вертикально'
AXIS_TOL = 1.0e-6  # футы. Сохраняем точность геометрии и на почти вертикальных трубах.
CONNECTION_TOL = 1.0e-5
PIPE_MIN_LENGTH = 0.1 / 12.0
PIPE_PORTS = (DB.ConnectorType.End, DB.ConnectorType.Curve, DB.ConnectorType.Physical)
Plan = namedtuple('Plan', 'pipe_id line lower upper end_links elbow outlet outlet_z run guards')


class AlignmentError(Exception):
    pass


class RollbackError(AlignmentError):
    pass


class PipeFilter(ISelectionFilter):
    def AllowElement(self, element):
        return isinstance(element, Pipe) and not element.IsPlaceholder

    def AllowReference(self, reference, point):
        return True


class RejectErrors(DB.IFailuresPreprocessor):
    def PreprocessFailures(self, accessor):
        for failure in accessor.GetFailureMessages():
            if failure.GetSeverity() != DB.FailureSeverity.Warning:
                return DB.FailureProcessingResult.ProceedWithRollBack
        return DB.FailureProcessingResult.Continue


def pipe_curve(pipe):
    location = pipe.Location
    if not isinstance(location, DB.LocationCurve):
        raise AlignmentError(u'Ось трубы недоступна.')
    curve = location.Curve
    if not isinstance(curve, DB.Line) or not curve.IsBound:
        raise AlignmentError(u'Для выравнивания требуется прямая труба.')
    return curve


def editable(element):
    if element.Pinned:
        raise AlignmentError(u'Труба или отвод закреплены.')
    if element.GroupId != DB.ElementId.InvalidElementId:
        raise AlignmentError(u'Труба или отвод находятся в группе Revit.')
    if element.Location is None or element.Location.IsReadOnly:
        raise AlignmentError(u'Геометрия трубы или отвода недоступна для изменения.')


def manager(element):
    if isinstance(element, DB.MEPCurve):
        return element.ConnectorManager
    if isinstance(element, DB.FamilyInstance) and element.MEPModel is not None:
        return element.MEPModel.ConnectorManager
    return None


def ports(element):
    connectors = manager(element)
    if connectors is None:
        return []
    return [port for port in connectors.Connectors if port.Domain == DB.Domain.DomainPiping
            and port.ConnectorType in PIPE_PORTS]


def key(port):
    return port.Owner.Id, port.Id


def find_port(doc, port_key):
    cm = manager(doc.GetElement(port_key[0]))
    port = cm.Lookup(port_key[1]) if cm is not None else None
    if port is None:
        raise AlignmentError(u'Revit изменил исходные коннекторы трубы или фитинга.')
    return port


def peers(port):
    if not port.IsConnected:
        return []
    return [other for other in port.AllRefs if other.Owner.Id != port.Owner.Id
            and other.Domain == DB.Domain.DomainPiping and other.ConnectorType in PIPE_PORTS
            and port.IsConnectedTo(other)]


def end_ports(pipe):
    return [port for port in ports(pipe) if port.ConnectorType == DB.ConnectorType.End]


def is_elbow(element):
    if not isinstance(element, DB.FamilyInstance):
        return False
    fitting = element.MEPModel
    return isinstance(fitting, MechanicalFitting) and fitting.PartType == DB.PartType.Elbow


def plan_alignment(pipe, min_length):
    curve = pipe_curve(pipe)
    a, b = curve.GetEndPoint(0), curve.GetEndPoint(1)
    lower, upper = (a, b) if a.Z <= b.Z else (b, a)
    target = DB.XYZ(lower.X, lower.Y, upper.Z)
    if upper.Z - lower.Z <= min_length:
        raise AlignmentError(u'Слишком маленький перепад высот для вертикальной трубы.')
    if upper.DistanceTo(target) <= 1.0e-9:
        return None
    editable(pipe)
    line = DB.Line.CreateBound(lower, target) if a.Z <= b.Z else DB.Line.CreateBound(target, lower)
    ends = sorted(end_ports(pipe), key=lambda port: port.Origin.DistanceTo(lower))
    if len(ends) != 2:
        raise AlignmentError(u'У трубы не удалось определить два конца.')
    bottom, top = ends
    bottom_links, top_links = peers(bottom), peers(top)
    end_links = [(key(port), key(other)) for port, linked in
                 ((bottom, bottom_links), (top, top_links)) for other in linked]
    guards = {}

    def remember(element, movable=()):
        for port in ports(element):
            port_key = key(port)
            point = port.Origin if port.Id not in movable else None
            if port_key in guards and guards[port_key][0] is not None:
                point = guards[port_key][0]
            guards[port_key] = (point, {key(other): port.Origin.DistanceTo(other.Origin)
                                        for other in peers(port)})

    remember(pipe, (top.Id,))
    for other in bottom_links:
        remember(other.Owner)

    elbow = outlet = outlet_z = run = None
    if len(top_links) == 1 and is_elbow(top_links[0].Owner):
        inlet = top_links[0]
        elbow_ports = end_ports(inlet.Owner)
        if len(elbow_ports) == 2:
            elbow = key(inlet)
            exit_port = next(port for port in elbow_ports if port.Id != inlet.Id)
            outlet = key(exit_port)
            outlet_z = exit_port.Origin.Z
            exit_links = peers(exit_port)
            # При ручной подгонке можно изменить только один соседний участок трубы.
            if (len(exit_links) == 1 and isinstance(exit_links[0].Owner, Pipe)
                    and exit_links[0].ConnectorType == DB.ConnectorType.End
                    and exit_links[0].Owner.Id != pipe.Id):
                run = key(exit_links[0])
            remember(inlet.Owner, (inlet.Id, exit_port.Id))
            for other in exit_links:
                movable = (other.Id,) if key(other) == run else ()
                remember(other.Owner, movable)
    if elbow is None:
        for other in top_links:
            remember(other.Owner)
    return Plan(pipe.Id, line, lower, target, end_links, elbow, outlet, outlet_z, run, guards)


def verify(doc, plan):
    curve = pipe_curve(doc.GetElement(plan.pipe_id))
    a, b = curve.GetEndPoint(0), curve.GetEndPoint(1)
    lower, upper = (a, b) if a.Z <= b.Z else (b, a)
    drift_xy = math.hypot(upper.X - lower.X, upper.Y - lower.Y)
    if (drift_xy > AXIS_TOL or lower.DistanceTo(plan.lower) > AXIS_TOL
            or upper.DistanceTo(plan.upper) > AXIS_TOL):
        raise AlignmentError(u'После пересчёта Revit не удалось сохранить вертикальную ось и отметки стояка.')
    if plan.outlet is not None and abs(find_port(doc, plan.outlet).Origin.Z - plan.outlet_z) > CONNECTION_TOL:
        raise AlignmentError(u'Revit изменил отметку трубы за верхним отводом.')
    for port_key, (position, original_links) in plan.guards.items():
        port = find_port(doc, port_key)
        if position is not None and port.Origin.DistanceTo(position) > CONNECTION_TOL:
            raise AlignmentError(u'Revit сдвинул нижнее подключение или дальний конец соседней трубы.')
        linked = peers(port)
        if {key(other) for other in linked} != set(original_links):
            raise AlignmentError(u'Не удалось сохранить исходные соединения.')
        if any(port.Origin.DistanceTo(other.Origin) > max(CONNECTION_TOL, original_links[key(other)])
               + AXIS_TOL for other in linked):
            raise AlignmentError(u'После выравнивания соединённые коннекторы разошлись.')


def disconnect(doc, pair):
    first, second = [find_port(doc, port_key) for port_key in pair]
    first.DisconnectFrom(second)


def reconnect(doc, pair):
    first, second = [find_port(doc, port_key) for port_key in pair]
    if first.Origin.DistanceTo(second.Origin) > CONNECTION_TOL:
        raise AlignmentError(u'Не удалось совместить коннекторы с исходными отводами.')
    if not first.IsConnectedTo(second):
        first.ConnectTo(second)


def move_elbow(doc, plan, aim_at=None):
    inlet = find_port(doc, plan.elbow)
    owner_id, origin = inlet.Owner.Id, inlet.Origin
    editable(inlet.Owner)
    offset = plan.upper.Subtract(origin)
    if offset.GetLength() > AXIS_TOL:
        DB.ElementTransformUtils.MoveElement(doc, owner_id, offset)
        doc.Regenerate()
    if aim_at is not None:
        direction = find_port(doc, plan.outlet).CoordinateSystem.BasisZ
        target = aim_at.Subtract(plan.upper)
        if math.hypot(direction.X, direction.Y) > AXIS_TOL and math.hypot(target.X, target.Y) > AXIS_TOL:
            angle = math.atan2(direction.X * target.Y - direction.Y * target.X,
                               direction.X * target.X + direction.Y * target.Y)
            if abs(angle) > 1.0e-8:
                axis = DB.Line.CreateBound(plan.upper, plan.upper.Add(DB.XYZ.BasisZ))
                DB.ElementTransformUtils.RotateElement(doc, owner_id, axis, angle)
                doc.Regenerate()


def adjust(doc, plan, strategy, min_length):
    pipe = doc.GetElement(plan.pipe_id)
    if strategy == 'direct' or plan.elbow is None:
        pipe.Location.Curve = plan.line
        return
    side_pair = None
    if strategy == 'local' and plan.run is not None:
        run_port = find_port(doc, plan.run)
        run = run_port.Owner
        editable(run)
        old_line = pipe_curve(run)
        a, b = old_line.GetEndPoint(0), old_line.GetEndPoint(1)
        replace_start = a.DistanceTo(run_port.Origin) < b.DistanceTo(run_port.Origin)
        far = b if replace_start else a
        side_pair = (plan.outlet, plan.run)
        disconnect(doc, side_pair)
    for pair in plan.end_links:
        disconnect(doc, pair)
    doc.GetElement(plan.pipe_id).Location.Curve = plan.line
    doc.Regenerate()
    move_elbow(doc, plan, far if side_pair is not None else None)
    if side_pair is not None:
        outlet = find_port(doc, plan.outlet)
        near = outlet.Origin
        segment = far.Subtract(near)
        if segment.GetLength() <= min_length or segment.DotProduct(outlet.CoordinateSystem.BasisZ) <= 0:
            raise AlignmentError(u'Для подгонки верхнего отвода не хватает длины соседней трубы.')
        line = DB.Line.CreateBound(near, far) if replace_start else DB.Line.CreateBound(far, near)
        doc.GetElement(plan.run[0]).Location.Curve = line
        doc.Regenerate()
        reconnect(doc, side_pair)
    for pair in plan.end_links:
        reconnect(doc, pair)


def cancel(transaction):
    try:
        status = transaction.GetStatus()
        if status == DB.TransactionStatus.Started:
            status = transaction.RollBack()
        if status not in (DB.TransactionStatus.Committed, DB.TransactionStatus.RolledBack):
            raise RollbackError()
    except Exception:
        raise RollbackError(u'Revit не подтвердил отмену. Повторные попытки остановлены.')


def apply(doc, plans, strategy, min_length):
    with DB.TransactionGroup(doc, TITLE) as group:
        if group.Start() != DB.TransactionStatus.Started:
            raise AlignmentError(u'Не удалось начать операцию в текущем документе.')
        try:
            with DB.Transaction(doc, TITLE) as tx:
                if tx.Start() != DB.TransactionStatus.Started:
                    raise AlignmentError(u'Не удалось открыть транзакцию.')
                try:
                    options = tx.GetFailureHandlingOptions()
                    options.SetFailuresPreprocessor(RejectErrors())
                    options.SetClearAfterRollback(True)
                    options.SetForcedModalHandling(True)
                    tx.SetFailureHandlingOptions(options)
                    for plan in plans:
                        adjust(doc, plan, strategy, min_length)
                    if tx.Commit() != DB.TransactionStatus.Committed:
                        raise AlignmentError(u'Revit отклонил изменение геометрии и соединений.')
                finally:
                    cancel(tx)
            for plan in plans:
                verify(doc, plan)
            if group.Assimilate() != DB.TransactionStatus.Committed:
                raise AlignmentError(u'Не удалось сохранить итоговую геометрию.')
        finally:
            cancel(group)


def align(doc, pipes):
    min_length = max(PIPE_MIN_LENGTH, doc.Application.ShortCurveTolerance)
    plans = [plan_alignment(pipe, min_length) for pipe in pipes]
    plans = [plan for plan in plans if plan is not None]
    if not plans:
        return
    strategies = ['direct']
    if any(plan.elbow is not None for plan in plans):
        strategies.append('move')
    if any(plan.run is not None for plan in plans):
        strategies.append('local')
    for strategy in strategies:
        try:
            apply(doc, plans, strategy, min_length)
            return
        except (RegenerationFailedException, OperationCanceledException, RollbackError):
            raise
        except AlignmentError as error:
            reason = error.args[0]
        except Exception:
            reason = u'Проверьте закрепление трубы и отводов, группы и ограничения соединений.'
    raise AlignmentError(reason)


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        TaskDialog.Show(TITLE, u'Сначала откройте проект Revit.')
        return
    doc = uidoc.Document
    filter_ = PipeFilter()
    try:
        pipes = [doc.GetElement(element_id) for element_id in uidoc.Selection.GetElementIds()]
        pipes = [pipe for pipe in pipes if filter_.AllowElement(pipe)]
        if not pipes:
            picked = uidoc.Selection.PickObject(ObjectType.Element, filter_,
                                               u'Выберите трубу для выравнивания вертикально (Esc — отмена)')
            pipes = [doc.GetElement(picked.ElementId)]
        align(doc, pipes)
    except OperationCanceledException:
        return
    except RegenerationFailedException:
        TaskDialog.Show(TITLE, u'Revit не смог пересчитать геометрию. Операция отменена.')
    except AlignmentError as error:
        TaskDialog.Show(TITLE, u'Не удалось выровнять трубу. ' + error.args[0])
    except Exception:
        TaskDialog.Show(TITLE, u'Не удалось выровнять трубу. Проверьте ограничения и соединения.')


if __name__ == '__main__':
    main()

