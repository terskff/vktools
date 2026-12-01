# -*- coding: utf-8 -*-
"""VK Tools | Вращение MEP элементов.
Автор: Богдан Терсков.
Revit 2023 / pyRevit (IronPython).
"""
from __future__ import division

import math
import os

from pyrevit import forms
from Autodesk.Revit import DB
from Autodesk.Revit.UI import TaskDialog
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from Autodesk.Revit.Exceptions import OperationCanceledException
from System.Collections.Generic import List
from System.Windows import Visibility

__title__ = u'Вращение MEP\nэлементов'
__author__ = u'Богдан Терсков'

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document
AXIS_TOL = 1.0e-7
LONGITUDINAL_COS = math.cos(math.radians(10.0))
MAX_GROUP_SIZE = 300
PHYSICAL_TYPES = (DB.ConnectorType.End, DB.ConnectorType.Curve,
                  DB.ConnectorType.Physical)


def connectors(element):
    """Only physical MEP connectors; never traverse logical system refs."""
    try:
        if isinstance(element, DB.MEPCurve):
            cm = element.ConnectorManager
        elif isinstance(element, DB.FamilyInstance):
            mm = element.MEPModel
            cm = mm.ConnectorManager if mm is not None else None
        else:
            return []
        if cm is None:
            return []
        return [c for c in cm.Connectors if c.ConnectorType in PHYSICAL_TYPES]
    except Exception:
        return []


def is_mep_element(element):
    return bool(element and connectors(element))


class MEPFilter(ISelectionFilter):
    def AllowElement(self, element):
        return is_mep_element(element)

    def AllowReference(self, reference, point):
        return True


def selected_point(reference):
    try:
        return reference.GlobalPoint
    except Exception:
        return None


def connector_refs(connector):
    """Connected physical owners; omit system and self references."""
    result = []
    try:
        for other in connector.AllRefs:
            if other.ConnectorType not in PHYSICAL_TYPES:
                continue
            owner = other.Owner
            if owner is not None and owner.Id != connector.Owner.Id:
                result.append(owner)
    except Exception:
        pass
    return result


def distance_to_element(point, elem, click_point=None):
    """Closest distance to a selected MEP element or its location."""
    try:
        if isinstance(elem.Location, DB.LocationCurve):
            return elem.Location.Curve.Distance(point)
    except Exception:
        pass
    points = [c.Origin for c in connectors(elem)]
    if points:
        return min(point.DistanceTo(p) for p in points)
    if click_point is not None:
        return point.DistanceTo(click_point)
    return 1.0e10


def get_anchor(rotating, reference, click_point=None):
    """Prefer the connector connected to the selected reference.
    Otherwise use the connector closest to the reference element.
    If rotating and reference are the same, use the clicked point.
    """
    ports = connectors(rotating)
    if not ports:
        raise ValueError(u'У выбранного элемента нет MEP-коннекторов.')
    if rotating.Id == reference.Id:
        if click_point is None:
            raise ValueError(u'Выберите точку возле нужного коннектора.')
        return min(ports, key=lambda c: c.Origin.DistanceTo(click_point))

    connected = [c for c in ports if any(o.Id == reference.Id for o in connector_refs(c))]
    candidates = connected if connected else ports
    return min(candidates, key=lambda c: distance_to_element(c.Origin, reference,
                                                             click_point))


def port_axis(connector):
    try:
        direction = connector.CoordinateSystem.BasisZ.Normalize()
    except Exception:
        raise ValueError(u'Не удалось определить направление коннектора.')
    if direction.GetLength() < AXIS_TOL:
        raise ValueError(u'Коннектор не задаёт ось вращения.')
    return DB.Line.CreateBound(connector.Origin,
                               connector.Origin.Add(direction.Multiply(10.0)))


def is_longitudinal(anchor, other):
    """Port opposite the selected anchor along its axis."""
    try:
        return (anchor.CoordinateSystem.BasisZ.Normalize().DotProduct(
                other.CoordinateSystem.BasisZ.Normalize()) < -LONGITUDINAL_COS)
    except Exception:
        return False


def has_longitudinal(rotating, anchor):
    for port in connectors(rotating):
        if port.Origin.DistanceTo(anchor.Origin) < AXIS_TOL:
            continue
        if is_longitudinal(anchor, port) and connector_refs(port):
            return True
    return False


def is_anchor_port(port, anchor_pos, anchor_normal):
    try:
        return (port.Origin.DistanceTo(anchor_pos) < 1.0e-4 and
                port.CoordinateSystem.BasisZ.Normalize().DotProduct(anchor_normal) > 0.99)
    except Exception:
        return False


def rotation_group(rotating, reference, anchor, with_network, with_longitudinal):
    """Traverse physical network except reference/anchor-side and (optionally)
    opposite longitudinal branch. Revit owns connection adaptation.
    """
    if not with_network:
        return [rotating.Id]

    anchor_pos = anchor.Origin
    anchor_normal = anchor.CoordinateSystem.BasisZ.Normalize()
    queue = [rotating]
    found = set([rotating.Id.IntegerValue])
    ids = [rotating.Id]
    ref_id = reference.Id.IntegerValue

    while queue:
        element = queue.pop(0)
        is_root = element.Id == rotating.Id
        for port in connectors(element):
            if is_root:
                if is_anchor_port(port, anchor_pos, anchor_normal):
                    continue
                if not with_longitudinal:
                    try:
                        n = port.CoordinateSystem.BasisZ.Normalize()
                        if n.DotProduct(anchor_normal) < -LONGITUDINAL_COS:
                            continue
                    except Exception:
                        pass
            for other in connector_refs(port):
                other_id = other.Id.IntegerValue
                if other_id == ref_id or other_id in found:
                    continue
                if not is_mep_element(other):
                    continue
                found.add(other_id)
                ids.append(other.Id)
                queue.append(other)
                if len(ids) > MAX_GROUP_SIZE:
                    raise ValueError(u'Подключённая сеть слишком большая для одного вращения. '
                                     u'Выберите участок меньшего размера.')
    return ids


def anchor_connected_to_reference(rotating, reference, anchor_pos):
    """Protect existing connection at rotation hinge, if there is one."""
    for port in connectors(rotating):
        if port.Origin.DistanceTo(anchor_pos) < 1.0e-4:
            if any(owner.Id == reference.Id for owner in connector_refs(port)):
                return True
    return False


class RotationWindow(forms.WPFWindow):
    def __init__(self, xaml_file, rotating, reference, anchor):
        forms.WPFWindow.__init__(self, xaml_file)
        self.rotating = rotating
        self.reference = reference
        self.anchor = anchor
        self.anchor_pos = anchor.Origin
        self.axis = port_axis(anchor)
        self.anchor_was_connected = any(o.Id == reference.Id for o in connector_refs(anchor))
        self.total_degrees = 0.0
        self.used_rotation = False
        self.accepted = False
        self.ids_to_rotate = None
        self.longitudinal_available = has_longitudinal(rotating, anchor)

        self.ClockwiseButton.Click += self.on_clockwise
        self.CounterClockwiseButton.Click += self.on_counterclockwise
        self.PlusButton.Click += self.on_plus
        self.MinusButton.Click += self.on_minus
        self.PresetButton.Click += self.on_preset
        self.RotateConnected.Checked += self.on_network_changed
        self.RotateConnected.Unchecked += self.on_network_changed
        self.AcceptButton.Click += self.on_accept
        self.CancelButton.Click += self.on_cancel
        for item in self.PresetButton.ContextMenu.Items:
            item.Click += self.on_preset_selected
        self.AcceptButton.IsEnabled = False
        self.LongRow.Visibility = Visibility.Collapsed
        self.LongConnected.IsEnabled = self.longitudinal_available

    def on_network_changed(self, sender, args):
        self.LongRow.Visibility = (Visibility.Visible if self.RotateConnected.IsChecked
                                   else Visibility.Collapsed)
        if not self.RotateConnected.IsChecked:
            self.LongConnected.IsChecked = False

    def current_angle(self):
        try:
            angle = float(self.AngleInput.Text.strip().replace(u',', u'.'))
        except Exception:
            raise ValueError(u'Введите угол числом, например 45 или 54,5.')
        if angle <= 0 or angle > 360:
            raise ValueError(u'Угол должен быть больше 0° и не превышать 360°.')
        return angle

    def change_angle(self, step):
        try:
            angle = float(self.AngleInput.Text.strip().replace(u',', u'.'))
        except Exception:
            angle = 45.0
        angle = max(0.1, min(360.0, angle + step))
        self.AngleInput.Text = u'{0:g}'.format(angle)

    def on_plus(self, sender, args):
        self.change_angle(1.0)

    def on_minus(self, sender, args):
        self.change_angle(-1.0)

    def on_preset(self, sender, args):
        self.PresetButton.ContextMenu.PlacementTarget = self.PresetButton
        self.PresetButton.ContextMenu.IsOpen = True

    def on_preset_selected(self, sender, args):
        self.AngleInput.Text = unicode(sender.Tag)

    def on_clockwise(self, sender, args):
        self.rotate(-1)

    def on_counterclockwise(self, sender, args):
        self.rotate(+1)

    def rotate(self, sign):
        tx = None
        try:
            angle = self.current_angle()
            if self.ids_to_rotate is None:
                ids = rotation_group(self.rotating, self.reference, self.anchor,
                                     bool(self.RotateConnected.IsChecked),
                                     bool(self.LongConnected.IsChecked))
                for element_id in ids:
                    element = doc.GetElement(element_id)
                    if element and element.Pinned:
                        raise ValueError(u'Элемент {} закреплён. Снимите закрепление для вращения.'.format(
                            element_id.IntegerValue))
            else:
                ids = self.ids_to_rotate

            net_ids = List[DB.ElementId]()
            for element_id in ids:
                net_ids.Add(element_id)

            tx = DB.Transaction(doc, u'VK Tools · Вращение MEP')
            tx.Start()
            DB.ElementTransformUtils.RotateElements(doc, net_ids,
                                                    self.axis, sign * math.radians(angle))
            doc.Regenerate()
            if self.anchor_was_connected and not anchor_connected_to_reference(
                    self.rotating, self.reference, self.anchor_pos):
                raise ValueError(u'Потеряно соединение с опорным элементом.')
            status = tx.Commit()
            if status != DB.TransactionStatus.Committed:
                raise ValueError(u'Revit не смог завершить поворот. Проверьте подключения.')
            self.ids_to_rotate = ids
            self.total_degrees += sign * angle
            self.used_rotation = True
            self.AcceptButton.IsEnabled = True
            self.RotateConnected.IsEnabled = False
            self.LongConnected.IsEnabled = False
            try:
                uidoc.RefreshActiveView()
            except Exception:
                pass
        except Exception as exc:
            if tx is not None and tx.GetStatus() == DB.TransactionStatus.Started:
                tx.RollBack()
            TaskDialog.Show(u'Вращение MEP элементов', unicode(exc))

    def on_accept(self, sender, args):
        if self.used_rotation:
            self.accepted = True
            self.Close()

    def on_cancel(self, sender, args):
        self.accepted = False
        self.Close()


def choose_elements():
    existing = []
    for element_id in uidoc.Selection.GetElementIds():
        el = doc.GetElement(element_id)
        if is_mep_element(el):
            existing.append(el)
    if len(existing) == 1:
        moving = existing[0]
    else:
        first = uidoc.Selection.PickObject(ObjectType.Element, MEPFilter(),
                     u'Выберите MEP-элемент для вращения (например, тройник)')
        moving = doc.GetElement(first.ElementId)

    second = uidoc.Selection.PickObject(ObjectType.Element, MEPFilter(),
                 u'Выберите опорный элемент возле нужного коннектора')
    reference = doc.GetElement(second.ElementId)
    anchor = get_anchor(moving, reference, selected_point(second))
    return moving, reference, anchor


def main():
    try:
        rotating, reference, anchor = choose_elements()
    except OperationCanceledException:
        return
    except Exception as exc:
        TaskDialog.Show(u'Вращение MEP элементов', unicode(exc))
        return

    group = DB.TransactionGroup(doc, u'VK Tools · Вращение MEP элементов')
    group.Start()
    try:
        view = RotationWindow(os.path.join(os.path.dirname(__file__), 'window.xaml'),
                              rotating, reference, anchor)
        view.ShowDialog()
        if view.accepted:
            group.Assimilate()
        else:
            group.RollBack()
            try:
                uidoc.RefreshActiveView()
            except Exception:
                pass
    except Exception as exc:
        if group.GetStatus() == DB.TransactionStatus.Started:
            group.RollBack()
        TaskDialog.Show(u'Вращение MEP элементов', unicode(exc))


main()
