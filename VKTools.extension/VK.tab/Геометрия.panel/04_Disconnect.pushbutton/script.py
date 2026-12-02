# -*- coding: utf-8 -*-
"""VK Tools | Разъединить коннекторы. Автор: Богдан Терсков."""
import os
import sys

from Autodesk.Revit import DB

__author__ = u'Богдан Терсков'

panel_path = os.path.dirname(os.path.dirname(__file__))
if panel_path not in sys.path:
    sys.path.append(panel_path)

from vk_geometry import GeometryError, links, pick, pick_port, port_at, ports, repeat, snapshot, verify_snapshot


def prepare(uidoc):
    doc = uidoc.Document
    element, point = pick(uidoc, u'Щёлкните по элементу возле стыка для разъединения')
    connected = [(port, links(port)) for port in ports(element) if port.IsConnected]
    candidates = [port for port, peers in connected if peers]
    if not candidates:
        raise GeometryError(u'У выбранного элемента нет подключённых коннекторов.')
    selected = pick_port(doc.ActiveView, candidates, point)
    neighbors = next(peers for port, peers in connected if port.Id == selected.Id)
    single_connection = len(neighbors) == 1
    if len(neighbors) > 1:
        owner_ids = {peer.Owner.Id.IntegerValue for peer in neighbors}
        neighbor, neighbor_point = pick(uidoc, u'У этого коннектора несколько подключений. Укажите соседний элемент.',
                                        lambda candidate: candidate.Id.IntegerValue in owner_ids)
        neighbors = [peer for peer in neighbors if peer.Owner.Id == neighbor.Id]
        other = pick_port(doc.ActiveView, neighbors, neighbor_point)
    else:
        other = neighbors[0]
    first_id, second_id = element.Id, other.Owner.Id
    first_port_id, second_port_id = selected.Id, other.Id
    first_state, second_state = snapshot(element), snapshot(other.Owner)
    # При разъединении врезки Revit может удалить служебный коннектор на оси трубы.
    first_removed = first_port_id if selected.ConnectorType == DB.ConnectorType.Curve and single_connection else None
    second_removed = second_port_id if other.ConnectorType == DB.ConnectorType.Curve and len(links(other)) == 1 else None

    def edit():
        first_port = port_at(doc, first_id, first_port_id)
        second_port = port_at(doc, second_id, second_port_id)
        first_port.DisconnectFrom(second_port)

        def verify():
            first_link = {(second_id.IntegerValue, second_port_id)}
            second_link = {(first_id.IntegerValue, first_port_id)}
            verify_snapshot(doc, first_id, first_state, expected_links=lambda index, refs:
                            refs - first_link if index == first_port_id else refs, removed_curve_port=first_removed)
            verify_snapshot(doc, second_id, second_state, expected_links=lambda index, refs:
                            refs - second_link if index == second_port_id else refs, removed_curve_port=second_removed)
        return verify
    return edit


if __name__ == '__main__':
    uidoc = __revit__.ActiveUIDocument
    repeat(uidoc, u'Разъединить коннекторы', lambda: prepare(uidoc),
           u'Revit не смог разъединить коннекторы с сохранением геометрии.')
