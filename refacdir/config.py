import json
import os
from refacdir.utils.app_paths import EXAMPLES_DIR, user_configs_dir
from refacdir.utils.logger import setup_logger

# Set up logger for config
logger = setup_logger('config')

class Config:
    EXAMPLE_CONFIG_JSON = os.path.join(EXAMPLES_DIR, "config_example.json")

    @staticmethod
    def configs_dir():
        """Active user configs directory (overridable via REFACDIR_CONFIGS_DIR for tests)."""
        return os.environ.get("REFACDIR_CONFIGS_DIR") or user_configs_dir()

    @staticmethod
    def resolve_config_path():
        """Resolve the active server config JSON path, preferring config.json."""
        configs_dir = Config.configs_dir()
        if not os.path.isdir(configs_dir):
            return Config.EXAMPLE_CONFIG_JSON

        configs = [
            f.path for f in os.scandir(configs_dir)
            if f.is_file() and f.path.endswith(".json")
        ]
        config_path = None
        for candidate in configs:
            basename = os.path.basename(candidate)
            if basename == "config.json":
                config_path = candidate
                break
            if basename != "config_example.json":
                config_path = candidate

        if config_path is None:
            config_path = Config.EXAMPLE_CONFIG_JSON
        return config_path

    def __init__(self, config_path=None):
        self.dict = {}
        self.foreground_color = None
        self.background_color = None
        self.weidr_loc = None
        self.print_settings = False
        self.debug = False
        self.server_port = 6001
        self.server_password = "<PASSWORD>"
        self.mcp_server_host = "localhost"
        # Falsy = disabled. Loopback-only until token auth is implemented --
        # see MCPServerExtension.refuses_to_start().
        self.mcp_server_port = 0
        self.mcp_server_token = ""
        # The LLM server for drafting actions; the API key is not kept here
        # (refacdir/llm/api_key.py). Empty URL: the backend's default. Empty
        # model: refacdir/llm/settings.py picks one.
        self.llm_backend = "ollama"
        self.llm_base_url = ""
        self.llm_model_name = ""
        self.llm_timeout_seconds = 180.0
        self.llm_thinking_model = "auto"
        # Ollama only. 0 and "": the model's and the server's default.
        self.llm_context_length = 0
        self.llm_keep_alive = ""
        # Requests per day to a server on another machine; 0: no limit.
        self.llm_daily_request_limit = 0
        self.llm_track_prompts_and_responses = False

        self.config_path = config_path if config_path is not None else Config.resolve_config_path()

        dict_set = False
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                self.dict = json.load(f)
            dict_set = True
        except Exception as e:
            logger.error(str(e))
            logger.error(f"Unable to load config. Ensure config.json is located in the configs directory: {Config.configs_dir()}")

        self.set_values(str,
                        "foreground_color",
                        "background_color",
                        "server_password")
        self.set_values(int, "server_port")
        self.set_values(bool, "debug")

        # Optional: only applied when present, so a config.json without them
        # does not log a failure for each one on every startup.
        self.set_present_values(str, "mcp_server_host", "mcp_server_token")
        self.set_present_values(int, "mcp_server_port")
        self.set_present_values(str, "llm_backend", "llm_base_url", "llm_model_name",
                                "llm_thinking_model", "llm_keep_alive")
        self.set_present_values(int, "llm_context_length", "llm_daily_request_limit")
        self.set_present_values(float, "llm_timeout_seconds")
        self.set_present_values(bool, "llm_track_prompts_and_responses")

        if dict_set and "weidr_loc" in self.dict:
            try:
                self.weidr_loc = self.validate_and_set_directory(key="weidr_loc")
            except Exception as e:
                logger.warning(f"weidr_loc not applied from config: {e}")

        if self.print_settings:
            self.print_config_settings()

    def validate_and_set_directory(self, key):
        loc = self.dict[key]
        if loc and loc.strip() != "":
            if "{HOME}" in loc:
                loc = loc.strip().replace("{HOME}", os.path.expanduser("~"))
            if "{{USER_HOME}}" in loc:
                loc = loc.strip().replace("{{USER_HOME}}", os.path.expanduser("~"))
            if not os.path.isdir(loc):
                raise Exception(f"Invalid location provided for {key}: {loc}")
            return loc
        return None

    def set_values(self, type, *names):
        for name in names:
            if type:
                try:
                    setattr(self, name, type(self.dict[name]))
                except Exception as e:
                    logger.error(str(e))
                    logger.error(f"Failed to set {name} from config.json file. Ensure the value is set and of the correct type.")
            else:
                try:
                    setattr(self, name, self.dict[name])
                except Exception as e:
                    logger.error(str(e))
                    logger.error(f"Failed to set {name} from config.json file. Ensure the key is set.")

    def set_present_values(self, type, *names):
        """Apply only the keys the config actually defines, leaving the rest at
        their constructor defaults without reporting a failure."""
        for name in names:
            if name not in self.dict:
                continue
            try:
                setattr(self, name, type(self.dict[name]))
            except Exception as e:
                logger.error(str(e))
                logger.error(f"Failed to set {name} from config.json file. Ensure the value is of the correct type.")

    def save_values(self, values: dict) -> None:
        """Write *values* to the user's config file and apply them here.

        The file is read again first, so edits made to it since startup are
        kept. While the bundled example is in use, config.json is created from
        it. Raises OSError or ValueError, with nothing changed, if the file
        cannot be read or written.
        """
        path = self.config_path
        if path == Config.EXAMPLE_CONFIG_JSON:
            path = Config.resolve_config_path()
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError(f"{path} does not hold a JSON object")
        if path == Config.EXAMPLE_CONFIG_JSON:
            os.makedirs(Config.configs_dir(), exist_ok=True)
            path = os.path.join(Config.configs_dir(), "config.json")
        data.update(values)
        tmp_path = path + ".tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4, ensure_ascii=False)
            os.replace(tmp_path, path)
        except (OSError, TypeError):
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise
        self.config_path = path
        self.dict = data
        for name, value in values.items():
            setattr(self, name, value)

    def print_config_settings(self):
        logger.info("Settings active:")
        if self.weidr_loc is not None:
            logger.info(f" - Using Weidr path at {self.weidr_loc}")
        else:
            pass
#            logger.info(f" - Simple image compare location is not set or invalid.")

config = Config()
