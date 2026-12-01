# -*- coding: utf-8 -*-
"""VK Tools | Создание отвода. Автор: Богдан Терсков."""
from __future__ import division

import math
import os
import sys

from pyrevit import forms, script
from Autodesk.Revit import DB
from Autodesk.Revit.DB.Plumbing import Pipe

__author__ = u'Богдан Терсков'

panel_path = os.path.dirname(os.path.dirname(__file__))
if panel_path not in sys.path:
    sys.path.append(panel_path)

from vk_geometry import (ANGLE_TOL, DISTANCE_TOL, GeometryError, axis, create_pipe, level_id,
                         links, pick, pick_port, pipe_ends, pipe_system_type, port_at, repeat,
                         snapshot, verify_snapshot)


TITLE = u'Создание отвода'
ANGLES = (15, 30, 45, 90)
DIRECTIONS = (u'Вверх', u'Вниз', u'Влево', u'Вправо')


class ElbowWindow(forms.WPFWindow):
    def __init__(self, config):
        forms.WPFWindow.__init__(self, os.path.join(os.path.dirname(__file__), 'window.xaml'),
                                 handle_esc=False)
        self.Angles.ItemsSource = [u'{}°'.format(angle) for angle in ANGLES]
        self.Directions.ItemsSource = list(DIRECTIONS)
        angle = config.get_option('angle', 45)
        direction = config.get_option('direction', 1)
        self.Angles.SelectedIndex = ANGLES.index(angle) if angle in ANGLES else 2
        self.Directions.SelectedIndex = direction if direction in range(len(DIRECTIONS)) else 1
        self.ApplyButton.Click += self.accept

    def accept(self, sender, event):
        self.DialogResult = True


def bend_direction(forward, view, angle, direction):
    def perpendicular(vector):
        return vector.Subtract(forward.Multiply(vector.DotProduct(forward)))

    up = perpendicular(DB.XYZ.BasisZ)
    if up.GetLength() < 1.e-6:
        # На вертикальном стояке плоскость поворота задаёт текущий вид.
        up = perpendicular(view.UpDirection)
        if up.GetLength() < 1.e-6:
            up = view.RightDirection.CrossProduct(forward)
    up = up.Normalize()
    right = forward.CrossProduct(up).Normalize()
    lateral = (up, up.Negate(), right.Negate(), right)[direction]
    radians = math.radians(angle)
    return forward.Multiply(math.cos(radians)).Add(lateral.Multiply(math.sin(radians))).Normalize()


def prepare(uidoc, angle, direction):
    doc = uidoc.Document
    pipe, point = pick(uidoc, u'Укажите трубу возле конца для установки отвода',
                       lambda element: isinstance(element, Pipe) and not element.IsPlaceholder)
    source = pick_port(doc.ActiveView, pipe_ends(pipe), point)
    if source.IsConnected:
        raise GeometryError(u'Этот конец трубы уже подключён. Укажите свободный конец.')
    system_type = pipe_system_type(doc, pipe)
    if system_type is None:
        raise GeometryError(u'У исходной трубы не определён тип системы.')

    pipe_id, source_id, type_id = pipe.Id, source.Id, pipe.GetTypeId()
    diameter = 2 * source.Radius
    start = source.Origin
    base_level_id = level_id(doc, pipe, start)
    state = snapshot(pipe, skip_id=source_id)
    heading = bend_direction(axis(source), doc.ActiveView, angle, direction)
    end = start.Add(heading.Multiply(max(600.0 / 304.8, 8 * diameter)))

    def edit():
        continuation = create_pipe(doc, system_type.Id, type_id, base_level_id, start, end, diameter)
        near, far = sorted(pipe_ends(continuation), key=lambda port: port.Origin.DistanceTo(start))
        continuation_id, near_id, far_id = continuation.Id, near.Id, far.Id
        elbow_id = doc.Create.NewElbowFitting(port_at(doc, pipe_id, source_id), near).Id

        def verify():
            verify_snapshot(doc, pipe_id, state)
            current_source = port_at(doc, pipe_id, source_id)
            current_near = port_at(doc, continuation_id, near_id)
            current_far = port_at(doc, continuation_id, far_id)
            if any([port.Owner.Id for port in links(tip)] != [elbow_id]
                   for tip in (current_source, current_near)):
                raise GeometryError(u'Revit не соединил обе трубы с отводом.')
            if (current_far.IsConnected or current_far.Origin.DistanceTo(end) > DISTANCE_TOL
                    or axis(current_far).DotProduct(heading) < 1.0 - ANGLE_TOL
                    or abs(2 * current_far.Radius - diameter) > 1.e-9
                    or abs(2 * current_source.Radius - diameter) > 1.e-9):
                raise GeometryError(u'Revit изменил заданное направление или диаметр трубы.')
        return verify
    return edit


if __name__ == '__main__':
    uidoc = __revit__.ActiveUIDocument
    config = script.get_config()
    window = ElbowWindow(config)
    if window.ShowDialog():
        config.angle = ANGLES[window.Angles.SelectedIndex]
        config.direction = window.Directions.SelectedIndex
        script.save_config()
        repeat(uidoc, TITLE, lambda: prepare(uidoc, config.angle, config.direction),
               u'Не удалось создать отвод. Проверьте угол, диаметр, длину трубы и настройки трассировки.')
