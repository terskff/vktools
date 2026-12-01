# -*- coding: utf-8 -*-
"""VK Tools | Разъединить. Автор: Богдан Терсков."""
import os
import sys

__author__ = u'Богдан Терсков'

panel_path = os.path.dirname(os.path.dirname(__file__))
if panel_path not in sys.path:
    sys.path.append(panel_path)

from vk_geometry import GeometryError, links, pick, port_at, ports, repeat, snapshot, verify_snapshot


def prepare(uidoc):
    doc = uidoc.Document
    first, _ = pick(uidoc, u'Выберите первый из соединённых MEP-элементов')
    second, _ = pick(uidoc, u'Выберите второй MEP-элемент',
                     lambda element: element.Id != first.Id and ports(element))
    first_id, second_id = first.Id, second.Id
    pairs = [(port.Id, other.Id) for port in ports(first) for other in links(port)
             if other.Owner.Id == second_id]
    if not pairs:
        raise GeometryError(u'Между выбранными элементами нет прямого соединения.')
    first_state, second_state = snapshot(first), snapshot(second)

    def edit():
        for a, b in pairs:
            first_port = port_at(doc, first_id, a)
            second_port = port_at(doc, second_id, b)
            if first_port.IsConnectedTo(second_port):
                first_port.DisconnectFrom(second_port)

        def verify():
            verify_snapshot(doc, first_id, first_state, expected_links=lambda _, refs:
                            {key for key in refs if key[0] != second_id.IntegerValue})
            verify_snapshot(doc, second_id, second_state, expected_links=lambda _, refs:
                            {key for key in refs if key[0] != first_id.IntegerValue})
        return verify
    return edit


if __name__ == '__main__':
    uidoc = __revit__.ActiveUIDocument
    repeat(uidoc, u'Разъединить', lambda: prepare(uidoc),
           u'Revit не смог разъединить элементы с сохранением геометрии.')
