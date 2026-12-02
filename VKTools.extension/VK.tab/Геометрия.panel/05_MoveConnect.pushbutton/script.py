# -*- coding: utf-8 -*-
"""VK Tools | Соединить коннекторы. Автор: Богдан Терсков."""
import os
import sys

__author__ = u'Богдан Терсков'

panel_path = os.path.dirname(os.path.dirname(__file__))
if panel_path not in sys.path:
    sys.path.append(panel_path)

from vk_geometry import CONNECT_TITLE, prepare_connect, repeat


if __name__ == '__main__':
    uidoc = __revit__.ActiveUIDocument
    repeat(uidoc, CONNECT_TITLE, lambda: prepare_connect(uidoc),
           u'Revit не смог переместить ветку или соединить коннекторы. Проверьте ограничения и типы систем.')
