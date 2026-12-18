import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402

MAC = ("/Applications/League of Legends.app/Contents/LoL/LeagueClient.app/Contents/Frameworks/"
       "LeagueClientUx.app/Contents/MacOS/LeagueClientUx --riotclient-auth-token=abc "
       "--app-port=49294 --remoting-auth-token=Xy-12_ab --region=EUW")
WIN = ('"D:\\Games\\Riot Games\\League of Legends\\LeagueClientUx.exe" "--riotclient-auth-token=abc" '
       '"--remoting-auth-token=Tok_en-9" "--app-port=61234" "--locale=tr_TR"\n'
       'EXE=D:\\Games\\Riot Games\\League of Legends\\LeagueClientUx.exe')


RIOT_CLIENT = ("/Users/Shared/Riot Games/Riot Client.app/Contents/Frameworks/Riot Client.app/Contents/MacOS/"
               "RiotClientServices --app-port=50001 --remoting-auth-token=riotclienttoken --launch-product=league_of_legends")


class ParseTest(unittest.TestCase):
    def test_riot_client_is_ignored(self):
        # Pick League even if the Riot Client line comes first (else every request 404s "Invalid URI format").
        self.assertEqual(server.parse_client_args(RIOT_CLIENT + "\n" + MAC), (49294, "Xy-12_ab"))
        self.assertIsNone(server.parse_client_args(RIOT_CLIENT))

    def test_mac_ps_line(self):
        self.assertEqual(server.parse_client_args(MAC), (49294, "Xy-12_ab"))

    def test_windows_quoted_command_line(self):
        self.assertEqual(server.parse_client_args(WIN), (61234, "Tok_en-9"))

    def test_nothing(self):
        self.assertIsNone(server.parse_client_args(""))
        self.assertIsNone(server.parse_client_args("chrome --app-port=1"))


class DiscoverTest(unittest.TestCase):
    def setUp(self):
        # These cover the command line path; keep the Windows ctypes check out (it would see no client on CI).
        patcher = mock.patch.object(server, "WINDOWS_FAST_SCAN", False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_failed_search_is_cached_briefly(self):
        lcu = server.LCU()
        with mock.patch.object(server, "client_command_lines", return_value="") as cmd, \
                mock.patch.object(server, "lockfile_candidates", return_value=[]):
            self.assertIsNone(lcu.discover())
            self.assertIsNone(lcu.discover())
            self.assertEqual(cmd.call_count, 1, "with the client closed, do not scan the process list on every query")

    def test_found_from_command_line(self):
        lcu = server.LCU()
        with mock.patch.object(server, "client_command_lines", return_value=WIN):
            self.assertEqual(lcu.discover(), (61234, "Tok_en-9"))

    def test_lockfile_fallback(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "lockfile")
            with open(path, "w") as f:
                f.write("LeagueClient:1144:49300:pa-ss:https")
            lcu = server.LCU()
            with mock.patch.object(server, "client_command_lines", return_value=""), \
                    mock.patch.object(server, "lockfile_candidates", return_value=[path]):
                self.assertEqual(lcu.discover(), (49300, "pa-ss"))


if __name__ == "__main__":
    unittest.main()
