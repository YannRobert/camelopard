import runpy
import unittest
from unittest import mock


class EntryPointTest(unittest.TestCase):

    def test_python_m_camelopard_runs_main(self):
        with mock.patch("camelopard.app.main") as main:
            runpy.run_module(
                "camelopard",
                run_name="__main__"
            )
        main.assert_called_once_with()
