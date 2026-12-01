# -*- coding: utf-8 -*-
"""VK Tools | О плагине. Автор: Богдан Терсков."""

import io
import json
import os
from datetime import datetime

import clr
from pyrevit import forms, script

clr.AddReference('System.Windows.Forms')
from System import TimeSpan, Uri
from System.Diagnostics import Process, ProcessStartInfo
from System.Windows import Clipboard, Vector
from System.Windows.Forms import Screen
from System.Windows.Interop import WindowInteropHelper
from System.Windows.Media import FontFamily
from System.Windows.Media.Imaging import BitmapCacheOption, BitmapImage
from System.Windows.Threading import DispatcherTimer


__author__ = u'Богдан Терсков'

BUNDLE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(BUNDLE, '..', '..', '..'))
EMAIL = 'terskofff@gmail.com'
TELEGRAM = 'https://t.me/terskovlab'


def release_labels(path):
    version = u'Версия не назначена'
    date = u'Дата выпуска не указана'
    try:
        with io.open(path, encoding='utf-8') as release_file:
            release = json.load(release_file)
        if release.get('version'):
            version = u'Версия {}'.format(release['version'])
        if release.get('release_date'):
            date = datetime.strptime(release['release_date'], '%Y-%m-%d').strftime('%d.%m.%Y')
    except (IOError, ValueError, TypeError, AttributeError) as error:
        script.get_logger().warning('VK Tools release.json: %s', error)
    return version, date


def load_bitmap(name, decode_width):
    bitmap = BitmapImage()
    bitmap.BeginInit()
    bitmap.CacheOption = BitmapCacheOption.OnLoad
    bitmap.DecodePixelWidth = decode_width
    bitmap.UriSource = Uri(os.path.join(BUNDLE, name))
    bitmap.EndInit()
    bitmap.Freeze()
    return bitmap


class AboutWindow(forms.WPFWindow):
    def __init__(self):
        forms.WPFWindow.__init__(self, os.path.join(BUNDLE, 'window.xaml'))
        font_uri = Uri(os.path.join(ROOT, 'resources', 'fonts', 'manrope') + os.sep)
        for key, family in (('BrandRegular', 'Manrope'), ('BrandMedium', 'Manrope Medium'),
                            ('BrandSemiBold', 'Manrope SemiBold'), ('BrandExtraBold', 'Manrope ExtraBold')):
            self.Resources[key] = FontFamily(font_uri, './#' + family)

        self.Portrait.ImageSource = load_bitmap('revit.png', 720)
        self.TelegramQr.Source = load_bitmap('telegram-qr.png', 0)
        self.VersionText.Text, self.ReleaseText.Text = release_labels(os.path.join(ROOT, 'release.json'))
        self.OpenMail.Content = EMAIL

        self.copy_feedback = set()
        self.feedback_timer = DispatcherTimer()
        self.feedback_timer.Interval = TimeSpan.FromMilliseconds(1800)
        self.feedback_timer.Tick += self.reset_copy
        self.SourceInitialized += self.fit_work_area
        self.Closed += self.cleanup
        self.DragArea.MouseLeftButtonDown += self.drag
        self.TitleClose.Click += self.close_window
        self.BottomClose.Click += self.close_window
        self.OpenMail.Click += self.open_mail
        self.OpenTelegram.Click += self.open_telegram
        self.LatestVersion.Click += self.open_telegram
        self.CopyEmail.Click += self.copy_email
        self.CopyTelegram.Click += self.copy_telegram

    def fit_work_area(self, sender, event):
        helper = WindowInteropHelper(self)
        handle = helper.Owner if helper.Owner.ToInt64() else helper.Handle
        area = Screen.FromHandle(handle).WorkingArea
        from System.Windows import PresentationSource
        source = PresentationSource.FromVisual(self)
        if source is not None and source.CompositionTarget is not None:
            logical_area = source.CompositionTarget.TransformFromDevice.Transform(Vector(area.Width, area.Height))
            scale = min(1.0, (logical_area.X - 24) / self.Width, (logical_area.Y - 24) / self.Height)
            self.Width *= scale
            self.Height *= scale

    def drag(self, sender, event):
        self.DragMove()

    def close_window(self, sender, event):
        self.Close()

    def open_mail(self, sender, event):
        self.open_uri('mailto:' + EMAIL, u'Почтовый клиент недоступен. Скопируйте адрес.')

    def open_telegram(self, sender, event):
        self.open_uri(TELEGRAM, u'Не удалось открыть Telegram. Скопируйте ссылку.')

    def open_uri(self, target, error_message):
        self.ActionStatus.Text = u''
        try:
            launch = ProcessStartInfo(target)
            launch.UseShellExecute = True
            started = Process.Start(launch)
            if started is not None:
                started.Dispose()
        except Exception as error:
            script.get_logger().debug('VK Tools link: %s', error)
            self.ActionStatus.Text = error_message

    def copy_email(self, sender, event):
        self.copy(sender, EMAIL)

    def copy_telegram(self, sender, event):
        self.copy(sender, TELEGRAM)

    def copy(self, button, value):
        self.ActionStatus.Text = u''
        try:
            Clipboard.SetText(value)
        except Exception as error:
            script.get_logger().debug('VK Tools clipboard: %s', error)
            button.Content = u'Повторить'
            self.ActionStatus.Text = u'Буфер обмена занят. Попробуйте ещё раз.'
        else:
            button.Content = u'Скопировано'
        self.copy_feedback.add(button)
        self.feedback_timer.Stop()
        self.feedback_timer.Start()

    def reset_copy(self, sender, event):
        self.feedback_timer.Stop()
        for button in self.copy_feedback:
            button.Content = u'Копировать'
        self.copy_feedback.clear()

    def cleanup(self, sender, event):
        self.feedback_timer.Stop()
        self.feedback_timer.Tick -= self.reset_copy
        self.copy_feedback.clear()


if __name__ == '__main__':
    AboutWindow().show_dialog()
