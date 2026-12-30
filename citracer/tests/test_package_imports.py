from __future__ import annotations

import importlib
import pkgutil
import unittest

import citracer


class PackageImportTest(unittest.TestCase):
    def test_all_library_modules_import_from_their_canonical_paths(self) -> None:
        module_names = sorted(
            module.name
            for module in pkgutil.walk_packages(
                citracer.__path__,
                prefix=f"{citracer.__name__}.",
            )
            if module.name != "citracer.__main__"
        )

        self.assertNotIn("citracer.visual", module_names)
        self.assertNotIn("citracer.timeline_visual", module_names)
        self.assertNotIn("citracer.intervention_visual", module_names)
        for module_name in module_names:
            with self.subTest(module=module_name):
                importlib.import_module(module_name)

