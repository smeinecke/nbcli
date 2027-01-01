"""Objects related to loading nbcli configuration."""

import os
from importlib.resources import files
import pynetbox
import requests
import urllib3
import yaml
from nbcli import logger, __version__
from nbcli.core.utils import ResMgr, auto_cast, get_nbcli_dir


class NbcliSession(requests.Session):
    """requests Session honoring explicit nbcli verify configuration."""

    def request(self, method, url, *args, **kwargs):
        """Keep a configured session verify value ahead of CA bundle env vars."""
        if kwargs.get("verify") is None and getattr(self, "_nbcli_verify_configured", False):
            kwargs["verify"] = self.verify
        return super().request(method, url, *args, **kwargs)


def build_http_session(reqconf):
    """Build a configured NbcliSession from a 'requests' config section."""
    session = NbcliSession()
    for key, value in (reqconf or {}).items():
        setattr(session, key, value)
    session._nbcli_verify_configured = "verify" in (reqconf or {})
    return session


class Config:
    """nbcli config Namespace."""

    def __init__(self, init=False, profile=None):
        """Create Config object.

        Args:
            init (bool): Seting True will create a new configuration file.
            profile (str): Name of the profile section to merge over the base
                configuration. Falls back to the NBCLI_PROFILE environment
                variable.
        """
        self.profile = profile or os.environ.get("NBCLI_PROFILE") or None
        uf = type("tree", (), {})()

        uf.dir = get_nbcli_dir()
        uf.user_config = uf.dir.joinpath("user_config.yml")
        uf.extdir = uf.dir.joinpath("user_extensions")
        uf.user_commands = uf.extdir.joinpath("user_commands.py")
        uf.user_views = uf.extdir.joinpath("user_views.py")

        self.user_files = uf

        if init:
            self._init()
            return

        self._load()

    def _init(self):
        """Create a new empty config file."""
        # Create user directory tree
        dirlist = [self.user_files.dir, self.user_files.extdir]
        for udir in dirlist:
            if udir.exists() and not udir.is_dir():
                logger.critical("%s exists, but is not a directory", str(udir.absolute()))
                raise FileExistsError(str(udir.absolute()))
            if not udir.exists():
                udir.mkdir(parents=True)
                udir.chmod(0o700)

        # Create user files
        filelist = [
            self.user_files.user_config,
            self.user_files.user_commands,
            self.user_files.user_views,
        ]
        for ufile in filelist:
            if ufile.exists():
                logger.info("%s already exists. Skipping.", str(ufile))
            else:
                ufile.touch()
                if ufile == self.user_files.user_config:
                    ufile.chmod(0o600)
                default = ufile.name + ".default"
                logger.debug(default)
                with open(str(ufile), "w") as fh:
                    fh.write((files("nbcli.user_defaults") / default).read_text())

        print("Edit pynetbox 'url' and 'token' entries in user_config.yml:")
        print("\t{}".format(str(self.user_files.user_config.absolute())))

    def _load(self):
        """Set attributes from config file or os environment variables."""
        conffile = self.user_files.user_config
        try:
            with open(str(conffile)) as fh:
                user_config = yaml.safe_load(fh) or {}
        except Exception as e:
            logger.critical("Error loading user_config!")
            logger.critical("Run: 'nbcli init' to create a user_config file")
            raise e

        if not isinstance(user_config, dict):
            raise ValueError(
                f"user_config must be a YAML mapping, got {type(user_config).__name__}"
            )

        profiles = user_config.pop("profiles", None) or {}
        if not isinstance(profiles, dict):
            raise ValueError("'profiles' in user_config.yml must be a mapping")
        self.profiles = profiles

        if self.profile:
            if self.profile not in profiles:
                available = ", ".join(sorted(profiles)) or "(none defined)"
                raise ValueError(
                    "Unknown profile '%s' in user_config.yml; available: %s"
                    % (self.profile, available)
                )
            profile_conf = profiles[self.profile]
            if not isinstance(profile_conf, dict):
                raise ValueError("Profile '%s' must be a mapping" % self.profile)
            for key, value in profile_conf.items():
                if not isinstance(value, dict):
                    raise ValueError(
                        "Section '%s' of profile '%s' must be a mapping" % (key, self.profile)
                    )
                base = user_config.get(key)
                merged = dict(base) if isinstance(base, dict) else {}
                merged.update(value)
                user_config[key] = merged

        for key, value in user_config.items():
            if isinstance(value, (dict, type(None))):
                setattr(self, key, value or {})

        # get envars - NBCLI_<SECTION>_<ATTR> overrides or creates sections
        for envkey in os.environ:
            if not envkey.startswith("NBCLI_"):
                continue
            section, _, attr = envkey[6:].partition("_")
            if not section or not attr:
                continue
            target = getattr(self, section.lower(), None)
            if not isinstance(target, dict):
                target = {}
                setattr(self, section.lower(), target)
            target[attr.lower()] = auto_cast(os.environ[envkey])


def get_session(init=False, profile=None):
    """Create and return pynetbox api object."""
    conf = Config(init=init, profile=profile)
    delattr(conf, "user_files")

    if init:
        return

    url = getattr(conf, "pynetbox", {}).get("url")
    if not url:
        raise ValueError("No 'url' set in the 'pynetbox' section of user_config.yml")
    del conf.pynetbox["url"]

    for legacy_key in ("private_key", "private_key_file"):
        if legacy_key in conf.pynetbox:
            logger.warning(
                "Ignoring unsupported pynetbox setting '%s' (removed in pynetbox 7.0.1).",
                legacy_key,
            )
            conf.pynetbox.pop(legacy_key)

    nb = pynetbox.api(url, **conf.pynetbox)
    del conf.pynetbox

    if hasattr(conf, "requests"):
        nb.http_session = build_http_session(conf.requests)
        del conf.requests

    if nb.http_session.verify is False:
        urllib3.disable_warnings()

    nb.http_session.headers["User-Agent"] = f"nbcli/{__version__}"

    nb.nbcli = type("nbcli", (), {})()

    resstr = (files("nbcli.core") / "resolve_reference.yml").read_text()
    resdict = yaml.safe_load(resstr)

    # 'nbcli' section is optional in user_config.yml - normalize it so
    # callers can rely on conf.nbcli being a dict
    nbcli_conf = getattr(conf, "nbcli", None)
    conf.nbcli = nbcli_conf if isinstance(nbcli_conf, dict) else {}

    # load resolve definitions for enabled NetBox plugins
    plugins = conf.nbcli.get("plugins") or []
    if isinstance(plugins, str):
        plugins = [plugins]

    for plugin in plugins:
        try:
            plugstr = (files("nbcli.core") / "resolve_reference_{}.yml".format(plugin)).read_text()
        except FileNotFoundError:
            logger.warning("No resolve definitions found for plugin '%s'", plugin)
            continue
        resdict.update(yaml.safe_load(plugstr) or {})

    nb.nbcli.rm = ResMgr(**resdict)

    nb.nbcli.logger = logger
    nb.nbcli.conf = conf

    return nb
