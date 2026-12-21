import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from prepare import parse_properties, validate_layout, verify_digest


class ImageBoundaryChecks(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads(Path(__file__).with_name('manifest.json').read_text())
        self.layout = {
            'block_devices': [{'name': 'super', 'size': str(self.manifest['super_bytes'])}],
            'groups': [{'name': self.manifest['group'],
                        'maximum_size': str(self.manifest['group_maximum_bytes'])}],
            'partitions': [{'name': name, 'size': str(size), 'group_name': self.manifest['group']}
                           for name, size in self.manifest['stock_partition_bytes'].items()]
        }

    def test_device_layout_accepts_measured_values(self):
        self.assertGreaterEqual(validate_layout(self.layout, self.manifest)['free_group_bytes'], 0)

    def test_different_super_partition_is_rejected(self):
        self.layout['block_devices'][0]['size'] = str(10 * 1024 ** 3)
        with self.assertRaisesRegex(ValueError, 'Super size'):
            validate_layout(self.layout, self.manifest)

    def test_replacement_that_does_not_fit_is_rejected(self):
        self.layout['partitions'][0]['size'] = self.manifest['super_bytes']
        with self.assertRaisesRegex(ValueError, 'exceed'):
            validate_layout(self.layout, self.manifest, self.manifest['super_bytes'])

    def test_unexpected_partition_or_vendor_change_is_rejected(self):
        altered = copy.deepcopy(self.layout)
        altered['partitions'][1]['size'] = 4096
        with self.assertRaises(ValueError):
            validate_layout(altered, self.manifest)
        self.layout['partitions'].append({'name': 'unknown', 'size': 4096,
                                          'group_name': self.manifest['group']})
        with self.assertRaises(ValueError):
            validate_layout(self.layout, self.manifest)

    def test_download_digest_accepts_only_matching_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'payload'
            path.write_bytes(b'published image bytes')
            expected = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(verify_digest(path, expected), expected)
            path.write_bytes(b'HTML download error instead of an image')
            with self.assertRaisesRegex(ValueError, 'Checksum mismatch'):
                verify_digest(path, expected)

    def test_build_properties_ignore_comments(self):
        props = parse_properties('# example\nro.build.version.sdk=34\nro.product.cpu.abi=arm64-v8a\n')
        self.assertEqual(props['ro.build.version.sdk'], '34')
        self.assertEqual(props['ro.product.cpu.abi'], 'arm64-v8a')


if __name__ == '__main__':
    unittest.main()
