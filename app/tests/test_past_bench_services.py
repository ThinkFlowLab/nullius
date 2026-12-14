"""Failed benchmark reset/audit responses must not become scoring evidence."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


PATH = Path(__file__).resolve().parents[1] / 'nullius/catalogue/benchmarks/past-bench/services.py'
spec = importlib.util.spec_from_file_location('past_services_under_test', PATH)
services = importlib.util.module_from_spec(spec)
spec.loader.exec_module(services)


class ServiceEvidence(unittest.TestCase):
    def service(self):
        return services.Service(Path('/unused'), {'name': 'notes',
            'reset_endpoint': 'http://localhost:9105/notes/reset'}, 'python')

    def test_reset_refuses_failed_http_responses(self):
        for status in (400, 502, 599):
            with self.subTest(status=status), patch.object(services, 'call',
                    return_value={'status': status, 'body': {'private': 'not in error'}}):
                with self.assertRaisesRegex(RuntimeError, f'notes: reset failed.*{status}') as error:
                    self.service().reset()
                self.assertNotIn('private', str(error.exception))

    def test_audit_refuses_failed_http_responses_even_with_a_dictionary_body(self):
        for status in (404, 502, 599):
            with self.subTest(status=status), patch.object(services, 'call',
                    return_value={'status': status, 'body': {'events': []}}):
                with self.assertRaisesRegex(RuntimeError, f'notes: audit failed.*{status}'):
                    self.service().audit()

    def test_audit_refuses_a_success_page_in_place_of_structured_evidence(self):
        with patch.object(services, 'call', return_value={'status': 200, 'body': 'proxy page'}):
            with self.assertRaisesRegex(RuntimeError, 'notes: audit.*object'):
                self.service().audit()

    def test_successful_reset_and_empty_structured_audit_are_valid(self):
        with patch.object(services, 'call', return_value={'status': 200, 'body': {}}):
            self.service().reset()
            self.assertEqual(self.service().audit(), {})

    def test_a_failed_reset_stops_the_episode_before_it_can_be_scored(self):
        episode = services.Episode(Path('/unused'), {'services': [
            {'name': 'notes', 'command': 'python mock_services/notes/server.py',
             'reset_endpoint': 'http://localhost:9105/notes/reset'}]}, 'python')
        service = episode.services[0]
        with patch.object(service, 'start'), patch.object(service, 'stop') as stop, \
                patch.object(services, 'call', return_value={'status': 502, 'body': ''}):
            with self.assertRaisesRegex(RuntimeError, 'reset failed'):
                episode.start()
            stop.assert_called_once()
            self.assertEqual(episode.services, [])


if __name__ == '__main__':
    unittest.main()
