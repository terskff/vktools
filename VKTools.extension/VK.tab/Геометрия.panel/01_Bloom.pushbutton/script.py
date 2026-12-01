# -*- coding: utf-8 -*-
"""VK Tools | Создание труб. Автор: Богдан Терсков."""
from __future__ import division

import os
import sys

from Autodesk.Revit import DB
from Autodesk.Revit.DB.Plumbing import Pipe, PipeSystemType, PipingSystemType
from Autodesk.Revit.Exceptions import ArgumentException, InvalidOperationException

__author__ = u'Богдан Терсков'

panel_path = os.path.dirname(os.path.dirname(__file__))
if panel_path not in sys.path:
    sys.path.append(panel_path)

from vk_geometry import (DISTANCE_TOL, ROUND, GeometryError, axis, create_pipe, level_id,
                         links, pick, pipe_ends, pipe_system_type, port_at, repeat, snapshot,
                         verify_snapshot)


TITLE = u'Создание труб'
LENGTH_FT = 100.0 / 304.8
NEUTRAL = (PipeSystemType.Fitting, PipeSystemType.Global, PipeSystemType.UndefinedSystemType)


def native_branch(doc, type_id, base_level_id, port, end):
    # Pipe.Create может добавить трубу до того, как сообщит об ошибке соединения.
    with DB.SubTransaction(doc) as trial:
        if trial.Start() != DB.TransactionStatus.Started:
            raise GeometryError(u'Не удалось начать создание участка трубы.')
        try:
            pipe = Pipe.Create(doc, type_id, base_level_id, port, end)
            if trial.Commit() != DB.TransactionStatus.Committed:
                raise GeometryError(u'Revit отклонил создание участка трубы.')
            return pipe
        except (ArgumentException, InvalidOperationException):
            if trial.GetStatus() != DB.TransactionStatus.Started:
                raise
            if trial.RollBack() != DB.TransactionStatus.RolledBack:
                raise GeometryError(u'Не удалось отменить создание участка трубы.')
            return None
        finally:
            if trial.GetStatus() == DB.TransactionStatus.Started:
                trial.RollBack()


def is_neutral(port):
    try:
        return port.PipeSystemType in NEUTRAL
    except InvalidOperationException:
        return True


def fallback_system_type(doc, neighbors):
    candidates = [pipe_system_type(doc, pipe) for pipe in neighbors]
    neighbor_types = {system.Id.IntegerValue: system for system in candidates if system is not None}
    if len(neighbor_types) == 1:
        return next(iter(neighbor_types.values()))
    systems = sorted(DB.FilteredElementCollector(doc).OfClass(PipingSystemType),
                     key=lambda system: system.Id.IntegerValue)
    if len(systems) == 1:
        return systems[0]
    return next((system for system in systems
                 if system.SystemClassification == DB.MEPSystemClassification.OtherPipe), None)


def prepare(uidoc):
    doc = uidoc.Document
    owner, _ = pick(uidoc, u'Выберите фитинг, арматуру или оборудование',
                    lambda element: isinstance(element, DB.FamilyInstance) and pipe_ends(element))
    ends = sorted(pipe_ends(owner), key=lambda port: port.Id)
    free = [port for port in ends if not port.IsConnected]
    if not free:
        raise GeometryError(u'У элемента нет свободных трубных коннекторов.')
    if any(port.Shape != ROUND or port.Radius <= 0 for port in free):
        raise GeometryError(u'Свободный коннектор не задаёт круглый диаметр трубы.')

    neighbors = [other.Owner for port in ends for other in links(port)
                 if isinstance(other.Owner, Pipe)]
    pipe_type_id = (neighbors[0].GetTypeId() if neighbors else
                    doc.GetDefaultElementTypeId(DB.ElementTypeGroup.PipeType))
    if pipe_type_id == DB.ElementId.InvalidElementId:
        raise GeometryError(u'В проекте не задан тип трубы.')

    branches = [(port.Id, port.Origin, port.Origin.Add(axis(port).Multiply(LENGTH_FT)),
                 2 * port.Radius, is_neutral(port)) for port in free]
    owner_id = owner.Id
    state = snapshot(owner)
    base_level_id = level_id(doc, owner, free[0].Origin)

    def edit():
        new_pipes = []
        fallback = None
        for port_id, start, end, diameter, neutral in branches:
            port = port_at(doc, owner_id, port_id)
            if neutral:
                pipe = native_branch(doc, pipe_type_id, base_level_id, port, end)
                if pipe is None:
                    if fallback is None:
                        fallback = fallback_system_type(doc, neighbors)
                    if fallback is None:
                        raise GeometryError(u'В проекте не найден подходящий тип системы для коннектора.')
                    pipe = create_pipe(doc, fallback.Id, pipe_type_id, base_level_id, start, end, diameter)
                    nearest = min(pipe_ends(pipe), key=lambda connector: connector.Origin.DistanceTo(start))
                    port_at(doc, owner_id, port_id).ConnectTo(nearest)
            else:
                pipe = Pipe.Create(doc, pipe_type_id, base_level_id, port, end)
            new_pipes.append((port_id, pipe.Id, start, end, diameter))

        def verify():
            new_links = {}
            for port_id, pipe_id, start, end, diameter in new_pipes:
                pipe = doc.GetElement(pipe_id)
                ends = sorted(pipe_ends(pipe), key=lambda port: port.Origin.DistanceTo(start))
                if (len(ends) != 2 or ends[0].Origin.DistanceTo(start) > DISTANCE_TOL
                        or ends[1].Origin.DistanceTo(end) > DISTANCE_TOL
                        or abs(pipe.Diameter - diameter) > 1.e-9 or ends[1].IsConnected):
                    raise GeometryError(u'Revit изменил длину, направление или диаметр новой трубы.')
                new_links[port_id] = {(pipe_id.IntegerValue, ends[0].Id)}
            verify_snapshot(doc, owner_id, state, expected_links=lambda index, refs:
                            refs | new_links.get(index, set()))
        return verify
    return edit


if __name__ == '__main__':
    uidoc = __revit__.ActiveUIDocument
    repeat(uidoc, TITLE, lambda: prepare(uidoc),
           u'Не удалось создать трубы. Проверьте тип трубы, диаметры и системы коннекторов.')
