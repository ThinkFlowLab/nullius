"""``nullius.ondisk``: a file written whole, a lock, a digest."""
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from unittest import mock

from nullius import ondisk


class Whole(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "file.json")

    def mode(self, path=None):
        return stat.S_IMODE(os.stat(path or self.path).st_mode)

    def left(self):
        return sorted(os.listdir(self.tmp))

    def test_text_and_bytes_land_whole(self):
        ondisk.write_whole(self.path, "é\nsecond line\n")
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), "é\nsecond line\n".encode())
        ondisk.write_whole(self.path, b"\x00\xff")
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), b"\x00\xff")
        self.assertEqual(self.left(), ["file.json"])
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.tmp)
        ondisk.write_whole("bare.json", "x")                       # a bare name: the current folder
        self.assertEqual(self.left(), ["bare.json", "file.json"])

    def test_the_mode_is_the_process_default_unless_one_is_asked(self):
        old = os.umask(0o027)
        self.addCleanup(os.umask, old)
        ondisk.write_whole(self.path, "x")
        self.assertEqual(self.mode(), 0o640)                       # 0666 less the umask
        ondisk.write_whole(self.path, "x", mode=0o600)
        self.assertEqual(self.mode(), 0o600)
        ondisk.write_whole(self.path, "x", mode=0o644)
        self.assertEqual(self.mode(), 0o644)

    def test_a_mode_the_umask_leaves_whole_is_the_files_from_its_creation(self):
        with mock.patch.object(os, "fchmod", side_effect=PermissionError("no chmod here")):
            ondisk.write_whole(self.path, "x", mode=0o600)
        self.assertEqual(self.mode(), 0o600)

    def test_a_mode_that_is_refused_leaves_no_file_and_no_open_descriptor(self):
        old = os.umask(0o027)
        self.addCleanup(os.umask, old)
        held = []
        def refuse(fd, mode):
            held.append(fd)
            raise PermissionError("no chmod here")
        with mock.patch.object(os, "fchmod", refuse):
            with self.assertRaises(PermissionError):
                ondisk.write_whole(self.path, "x", mode=0o644)     # the umask took a bit off
        self.assertEqual(self.left(), [])
        with self.assertRaises(OSError):
            os.fstat(held[0])

    def test_it_is_first_written_beside_its_path_under_a_name_of_its_own_with_its_mode(self):
        seen, rename = [], os.replace
        def spy(src, dst):
            seen.append((os.path.dirname(src), os.path.basename(src), stat.S_IMODE(os.stat(src).st_mode)))
            return rename(src, dst)
        with mock.patch.object(os, "replace", spy):
            ondisk.write_whole(self.path, "x", mode=0o600)
            ondisk.write_whole(self.path, "y", mode=0o600)
        self.assertEqual([s[0] for s in seen], [self.tmp, self.tmp])   # a rename within one folder, never across devices
        self.assertNotEqual(seen[0][1], seen[1][1])
        self.assertEqual([s[2] for s in seen], [0o600, 0o600])

    def test_a_folder_that_is_gone_is_an_error_and_is_not_made_again(self):
        gone = os.path.join(self.tmp, "gone")
        with self.assertRaises(FileNotFoundError):
            ondisk.write_whole(os.path.join(gone, "file.json"), "x")
        self.assertEqual(self.left(), [])

    def test_a_function_is_handed_the_file_and_what_it_writes_lands_whole(self):
        def two(f):
            f.write("first\n")
            f.write("é\n")
        ondisk.write_whole(self.path, two, mode=0o600)
        def stops(f):
            f.write("half")
            raise ValueError("stopped")
        with self.assertRaises(ValueError):
            ondisk.write_whole(self.path, stops)
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), "first\né\n".encode())
        self.assertEqual((self.mode(), self.left()), (0o600, ["file.json"]))

    def test_a_write_that_fails_leaves_the_file_as_it_was_and_nothing_beside_it(self):
        ondisk.write_whole(self.path, "kept")
        with mock.patch.object(os, "replace", side_effect=OSError("no rename")):
            with self.assertRaises(OSError):
                ondisk.write_whole(self.path, "lost")
        with self.assertRaises(TypeError):
            ondisk.write_whole(self.path, 42)
        with open(self.path) as f:
            self.assertEqual(f.read(), "kept")
        self.assertEqual(self.left(), ["file.json"])

    def test_a_write_whose_folder_is_renamed_leaves_nothing_in_it(self):
        folder, moved, rename = os.path.join(self.tmp, "c"), os.path.join(self.tmp, "moved"), os.replace
        os.mkdir(folder)
        def renamed_first(src, dst):
            rename(folder, moved)                                  # another process, just before this write's rename
            return rename(src, dst)
        with mock.patch.object(os, "replace", renamed_first), self.assertRaises(FileNotFoundError):
            ondisk.write_whole(os.path.join(folder, "file.json"), "x")
        self.assertEqual((self.left(), os.listdir(moved)), (["moved"], []))

    @unittest.skipIf(os.geteuid() == 0, "root lists any folder")
    def test_a_folder_its_writer_cannot_list_is_written_all_the_same(self):
        os.chmod(self.tmp, 0o300)                                  # write and search, no read
        self.addCleanup(os.chmod, self.tmp, 0o700)
        ondisk.write_whole(self.path, "x", mode=0o600)
        os.chmod(self.tmp, 0o700)
        with open(self.path) as f:
            self.assertEqual((f.read(), self.mode(), self.left()), ("x", 0o600, ["file.json"]))

    def test_a_folder_that_cannot_be_held_is_written_by_its_name(self):
        real = os.open
        def no_folder(name, flags, *rest, **kw):
            if flags & os.O_DIRECTORY:
                raise OSError(24, "Too many open files")
            return real(name, flags, *rest, **kw)
        with mock.patch.object(os, "open", no_folder):
            ondisk.write_whole(self.path, "x")
            with mock.patch.object(os, "replace", side_effect=OSError("no rename")), self.assertRaises(OSError):
                ondisk.write_whole(self.path, "lost")
        with open(self.path) as f:
            self.assertEqual((f.read(), self.left()), ("x", ["file.json"]))

    def test_one_free_descriptor_is_enough(self):
        ondisk.write_whole(self.path, "old")
        script = textwrap.dedent("""
            import os, resource, sys
            from nullius import ondisk
            resource.setrlimit(resource.RLIMIT_NOFILE, (64, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
            held = []
            try:
                while True:
                    held.append(os.open(os.devnull, os.O_RDONLY))
            except OSError:
                os.close(held.pop())                       # exactly one left
            ondisk.write_whole(sys.argv[1], "new")
        """)
        app = os.path.dirname(os.path.dirname(os.path.abspath(ondisk.__file__)))
        subprocess.run([sys.executable, "-c", script, self.path], check=True, env={**os.environ, "PYTHONPATH": app})
        with open(self.path) as f:
            self.assertEqual((f.read(), self.left()), ("new", ["file.json"]))

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "descriptors counted from /proc")
    def test_a_name_that_fails_holds_no_descriptor(self):
        before = len(os.listdir("/proc/self/fd"))
        with mock.patch.object(ondisk.uuid, "uuid4", side_effect=OSError("no name")):
            for _ in range(4):
                with self.assertRaises(OSError):
                    ondisk.write_whole(self.path, "x")
        self.assertEqual((len(os.listdir("/proc/self/fd")), self.left()), (before, []))

    def test_writers_of_one_file_at_once_each_finish_and_one_of_them_wins(self):
        texts = [str(i) * 4096 for i in range(16)]
        gate, rename, failed = threading.Barrier(len(texts), timeout=5), os.replace, []
        def held_rename(src, dst):
            gate.wait()                                            # every writer has written its own file, none has renamed
            return rename(src, dst)
        def write(text):
            try:
                ondisk.write_whole(self.path, text)
            except Exception as e:                                 # noqa: BLE001 - the failure under test
                failed.append(e)
        with mock.patch.object(os, "replace", held_rename):
            threads = [threading.Thread(target=write, args=(t,)) for t in texts]
            for t in threads: t.start()
            for t in threads: t.join(10)
        self.assertEqual(failed, [])
        with open(self.path) as f:
            self.assertIn(f.read(), texts)
        self.assertEqual(self.left(), ["file.json"])


class Lock(unittest.TestCase):
    def test_one_holder_at_a_time(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "thing.lock")
        inside, order = threading.Event(), []
        def second():
            inside.wait(5)
            with ondisk.locked(path):
                order.append("second")
        t = threading.Thread(target=second)
        t.start()
        with ondisk.locked(path):
            inside.set()
            t.join(0.3)
            self.assertTrue(t.is_alive())
            order.append("first")
        t.join(5)
        self.assertEqual(order, ["first", "second"])
        with self.assertRaises(ValueError):                        # given back when the holder fails too
            with ondisk.locked(path):
                raise ValueError("inside")
        with ondisk.locked(path):
            pass


    def lock_path(self):
        tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, tmp, True)
        return tmp, os.path.join(tmp, "thing.lock")

    def test_two_first_holders_under_a_strict_umask_both_get_it(self):
        # the second, refused while the first sets the new file's mode, tries again instead of failing
        tmp, path = self.lock_path()
        old = os.umask(0o277); self.addCleanup(os.umask, old)
        real, paused, resume, got = os.fchmod, threading.Event(), threading.Event(), []

        def fchmod(fd, mode):
            if not paused.is_set():
                paused.set(); resume.wait(5)
            real(fd, mode)

        def hold():
            with ondisk.locked(path):
                got.append(1)
        with mock.patch.object(os, "fchmod", fchmod):
            one = threading.Thread(target=hold); one.start(); self.assertTrue(paused.wait(5))
            two = threading.Thread(target=hold); two.start(); two.join(0.2)
            resume.set(); one.join(5); two.join(5)
        self.assertEqual(got, [1, 1])
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with ondisk.locked(path):                                  # and again, the file there
            pass
        self.assertEqual(os.listdir(tmp), ["thing.lock"])

    def test_a_write_only_lock_in_a_folder_that_cannot_be_written_is_held(self):
        tmp, path = self.lock_path()
        open(path, "w").close(); os.chmod(path, 0o200); os.chmod(tmp, 0o500)
        self.addCleanup(os.chmod, tmp, 0o700)
        with ondisk.locked(path):
            pass

    def test_no_hard_link_is_needed(self):
        tmp, path = self.lock_path()
        with mock.patch.object(os, "link", side_effect=OSError(95, "Operation not supported")):
            with ondisk.locked(path):
                pass

    def test_a_lock_that_cannot_be_made_holds_no_descriptor(self):
        tmp, path = self.lock_path()
        old = os.umask(0o277); self.addCleanup(os.umask, old)                  # a new file that needs its mode set
        before = len(os.listdir("/proc/self/fd"))
        with mock.patch.object(os, "fchmod", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                with ondisk.locked(path):
                    pass
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)
        with ondisk.locked(path):                                  # the file left is the lock, held as any other
            pass

    def test_a_maker_that_fails_after_another_entered_never_lets_a_third_in(self):
        tmp, path = self.lock_path()
        old = os.umask(0o277); self.addCleanup(os.umask, old)
        paused, resume, inside, leave, order = threading.Event(), threading.Event(), threading.Event(), threading.Event(), []

        def fchmod(fd, mode):
            paused.set(); resume.wait(5)
            raise OSError(5, "Input/output error")

        def make():
            with self.assertRaises(OSError):
                with ondisk.locked(path):
                    order.append("A")

        def second():
            with ondisk.locked(path):
                inside.set(); leave.wait(5); order.append("B")

        def third():
            with ondisk.locked(path):
                order.append("C")
        with mock.patch.object(os, "fchmod", fchmod):
            a = threading.Thread(target=make); a.start(); self.assertTrue(paused.wait(5))
            b = threading.Thread(target=second); b.start(); self.assertTrue(inside.wait(5))
            resume.set(); a.join(5)
        c = threading.Thread(target=third); c.start(); c.join(0.3)
        self.assertTrue(c.is_alive())                              # B still holds the one lock
        leave.set(); b.join(5); c.join(5)
        self.assertEqual(order, ["B", "C"])

    def test_a_lock_left_by_a_maker_killed_before_its_mode_is_used_again(self):
        tmp, path = self.lock_path()
        app = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(ondisk.__file__))))
        killed = textwrap.dedent(f"""
            import os, signal, sys
            sys.path.insert(0, {os.path.join(app, "app")!r})
            from nullius import ondisk
            os.umask(0o277)
            os.fchmod = lambda fd, mode: os.kill(os.getpid(), signal.SIGKILL)
            with ondisk.locked({path!r}):
                pass
        """)
        self.assertEqual(subprocess.run([sys.executable, "-c", killed]).returncode, -9)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o400)
        later = f"import sys; sys.path.insert(0, {os.path.join(app, 'app')!r}); from nullius import ondisk\nwith ondisk.locked({path!r}): pass"
        for _ in range(2):
            self.assertEqual(subprocess.run([sys.executable, "-c", later], capture_output=True).returncode, 0)
        self.assertEqual(os.listdir(tmp), ["thing.lock"])

    def test_a_linked_lock_is_refused(self):
        tmp, path = self.lock_path()
        target = os.path.join(tmp, "elsewhere")
        open(target, "w").close(); os.symlink(target, path)
        with self.assertRaises(OSError):
            with ondisk.locked(path):
                pass

class Digest(unittest.TestCase):
    def test_it_is_the_sha256_of_the_bytes(self):
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"a" * (3 << 20) + b"tail")
        self.addCleanup(os.unlink, f.name)
        self.assertEqual(ondisk.sha256_of(f.name), hashlib.sha256(b"a" * (3 << 20) + b"tail").hexdigest())


if __name__ == "__main__":
    unittest.main()
