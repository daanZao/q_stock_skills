"""最小 `.env` 加载器测试（ADR 0024 §7，issue #269）：纯本地、不触网不触库。

覆盖：解析规则（引号/注释/空行/无 `=` 行/`export ` 前缀）、环境变量永远优先、
`QSTOCK_ENV_FILE` 显式覆盖、向上找仓库根（含 `pyproject.toml` 的目录）、缺文件
不算错、幂等。用例一律用 `environ={}` 注入普通 dict，不污染进程环境（默认
`os.environ` 的那条用例在 finally 清理注入的键）。不读墙钟。
"""

import os

from qstock_core.runtime import env_file


class TestParse:
    def test_key_value_comments_blank_and_missing_equals(self):
        text = "\n".join([
            "# 整行注释",
            "   ",
            "A=1",
            "B = hello world ",
            "no-equals-line",
            "= orphan",
            "EMPTY=",
            "",
            "  # 缩进注释",
            "C=a=b",  # 只按第一个 = 切分，值里可含 =
        ])
        assert env_file.parse_env_text(text) == {
            "A": "1",
            "B": "hello world",
            "EMPTY": "",
            "C": "a=b",
        }

    def test_quotes_stripped_only_when_paired(self):
        text = "\n".join([
            "D=\"double quoted\"",
            "S='single quoted'",
            "M=\"mixed'",
            "U='unmatched",
            "Q=''",
        ])
        assert env_file.parse_env_text(text) == {
            "D": "double quoted",
            "S": "single quoted",
            "M": "\"mixed'",  # 两端不成对 → 原样保留
            "U": "'unmatched",
            "Q": "",
        }

    def test_export_prefix_accepted(self):
        assert env_file.parse_env_text("export K=V\n") == {"K": "V"}

    def test_inline_hash_is_part_of_value(self):
        # 最小加载器只认整行注释，不猜行内 # 语义（见模块头注）
        assert env_file.parse_env_text("K=v # not a comment\n") == {
            "K": "v # not a comment"
        }


class TestFind:
    def _repo(self, tmp_path, *, with_env: bool = True):
        root = tmp_path / "repo"
        (root / "src" / "pkg").mkdir(parents=True)
        (root / "pyproject.toml").write_text("[project]\nname='x'\n")
        env_path = root / ".env"
        if with_env:
            env_path.write_text("K=V\n")
        return root, root / "src" / "pkg", env_path

    def test_walks_up_to_pyproject_root(self, tmp_path, monkeypatch):
        monkeypatch.delenv(env_file.ENV_FILE_OVERRIDE, raising=False)
        _, deep, env_path = self._repo(tmp_path)
        assert env_file.find_env_file(start=deep) == env_path
        assert env_file.find_env_file(start=deep / "..") == env_path

    def test_repo_root_without_env_file_returns_none(self, tmp_path, monkeypatch):
        monkeypatch.delenv(env_file.ENV_FILE_OVERRIDE, raising=False)
        _, deep, _ = self._repo(tmp_path, with_env=False)
        assert env_file.find_env_file(start=deep) is None

    def test_override_env_var_wins_over_repo_root(self, tmp_path, monkeypatch):
        _, deep, repo_env = self._repo(tmp_path)
        custom = tmp_path / "custom.env"
        custom.write_text("K=custom\n")
        monkeypatch.setenv(env_file.ENV_FILE_OVERRIDE, str(custom))
        found = env_file.find_env_file(start=deep)
        assert found == custom
        assert found != repo_env

    def test_override_pointing_to_missing_file_is_none_not_error(
        self, tmp_path, monkeypatch
    ):
        _, deep, _ = self._repo(tmp_path)
        monkeypatch.setenv(env_file.ENV_FILE_OVERRIDE, str(tmp_path / "absent.env"))
        assert env_file.find_env_file(start=deep) is None

    def test_explicit_override_argument_wins_over_env_var(
        self, tmp_path, monkeypatch
    ):
        _, deep, _ = self._repo(tmp_path)
        other = tmp_path / "other.env"
        other.write_text("K=other\n")
        monkeypatch.setenv(env_file.ENV_FILE_OVERRIDE, str(tmp_path / "absent.env"))
        assert env_file.find_env_file(start=deep, override=str(other)) == other
        # override="" 是"未显式指定"的哨兵（falsy）→ 回落默认定位
        assert env_file.find_env_file(start=deep, override="") is not None


class TestLoad:
    def test_only_fills_unset_keys_env_wins(self, tmp_path):
        env_path = tmp_path / ".env"
        env_path.write_text("API_KEY=from-file\nOTHER=file-value\n")
        environ = {"API_KEY": "from-env"}
        applied = env_file.load_env_file(env_path, environ=environ)
        assert applied == {"OTHER": "file-value"}
        assert environ["API_KEY"] == "from-env"  # 环境变量永远优先
        assert environ["OTHER"] == "file-value"

    def test_existing_empty_env_value_is_not_overwritten(self, tmp_path):
        env_path = tmp_path / ".env"
        env_path.write_text("API_KEY=from-file\n")
        environ = {"API_KEY": ""}
        assert env_file.load_env_file(env_path, environ=environ) == {}
        assert environ["API_KEY"] == ""  # 键已存在即不覆盖（是否可用由调用方判定）

    def test_idempotent_second_call_applies_nothing(self, tmp_path):
        env_path = tmp_path / ".env"
        env_path.write_text("A=1\nB=2\n")
        environ: dict[str, str] = {}
        assert env_file.load_env_file(env_path, environ=environ) == {"A": "1", "B": "2"}
        assert env_file.load_env_file(env_path, environ=environ) == {}
        assert environ == {"A": "1", "B": "2"}

    def test_missing_file_is_not_error(self, tmp_path):
        environ: dict[str, str] = {}
        assert env_file.load_env_file(tmp_path / "absent.env", environ=environ) == {}
        assert environ == {}

    def test_missing_default_location_is_not_error(self, tmp_path, monkeypatch):
        # 无 pyproject.toml 的临时目录 + 覆盖指向缺失文件 → 空结果不报错
        monkeypatch.setenv(env_file.ENV_FILE_OVERRIDE, str(tmp_path / "absent.env"))
        environ: dict[str, str] = {}
        assert env_file.load_env_file(environ=environ) == {}
        assert environ == {}

    def test_uses_repo_root_via_start(self, tmp_path, monkeypatch):
        monkeypatch.delenv(env_file.ENV_FILE_OVERRIDE, raising=False)
        root = tmp_path / "repo"
        deep = root / "src" / "pkg"
        deep.mkdir(parents=True)
        (root / "pyproject.toml").write_text("[project]\n")
        (root / ".env").write_text("ONLY_IN_FILE=7\n")
        environ: dict[str, str] = {}
        applied = env_file.load_env_file(start=deep, environ=environ)
        assert applied == {"ONLY_IN_FILE": "7"}

    def test_default_environ_is_os_environ_and_env_wins(
        self, tmp_path, monkeypatch
    ):
        """缺省 environ=os.environ：已有进程环境变量不被覆盖，缺的键被补上。"""
        existing = "QSTOCK_TEST_ENVFILE_EXISTING_KEY"
        fresh = "QSTOCK_TEST_ENVFILE_FRESH_KEY"
        monkeypatch.setenv(existing, "from-env")
        monkeypatch.delenv(fresh, raising=False)
        env_path = tmp_path / "os.env"
        env_path.write_text(f"{existing}=from-file\n{fresh}=from-file\n")
        try:
            applied = env_file.load_env_file(env_path)
            assert existing not in applied
            assert os.environ[existing] == "from-env"
            assert applied == {fresh: "from-file"}
            assert os.environ[fresh] == "from-file"
        finally:
            # 默认 environ 是真实进程环境：手工还原，避免键泄漏到其他用例
            os.environ.pop(fresh, None)
