# -*- coding: utf-8 -*-
"""VK Tools | Переместить и выровнять. Автор: Богдан Терсков."""
import os
import sys

__author__ = u'Богдан Терсков'

panel_path = os.path.dirname(os.path.dirname(__file__))
if panel_path not in sys.path:
    sys.path.append(panel_path)

from vk_geometry import prepare_move, repeat


if __name__ == '__main__':
    uidoc = __revit__.ActiveUIDocument
    repeat(uidoc, u'Переместить и выровнять', lambda: prepare_move(uidoc, True),
           u'Revit отклонил перемещение или подключение. Проверьте ограничения и типы систем.')
