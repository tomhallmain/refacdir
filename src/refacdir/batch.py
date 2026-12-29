from enum import Enum
import os
import threading
import yaml

from refacdir.archive_extractor import ArchiveExtractor
from refacdir.backup.backup_manager import BackupManager
from refacdir.backup.backup_mapping import BackupMode, FileMode, HashMode, BackupMapping

from refacdir.batch_renamer import BatchRenamer, Location, DirectoryFlattener
from refacdir.config import Config
from refacdir.directory_observer import DirectoryObserver, media_file_types
from refacdir.duplicate_remover import DuplicateRemover
from refacdir.filename_ops import FilenameMappingDefinition, FiletypesDefinition
from refacdir.image_categorizer import ImageCategorizer
from refacdir.named_subdir_collector import NamedSubdirCollector
from refacdir.trash_remover import TrashRemover
from refacdir import user_search_funcs
from lib.app_paths import app_data_dir
from lib.translations import LocalizedText, _, localized_str
from lib.utils import Utils
from lib.logger import setup_logger

# Set up logger for batch operations
logger = setup_logger('batch')


def _enum_member(enum_class, mapping, key, default):
    """The member of *enum_class* that *mapping* names under *key*."""
    if key not in mapping:
        return default
    value = mapping[key]
    if not isinstance(value, str) or value not in enum_class.__members__:
        raise Exception(
            LocalizedText("Invalid {0}: {1}. Must be one of: {2}", key, value, ", ".join(enum_class.__members__))
        )
    return enum_class[value]


class BatchCancelled(Exception):
    """Raised at a checkpoint in ``BatchJob`` once cancellation is requested."""


class BatchArgs:
    def __init__(self, recache_configs=False, configs=None):
        self.verbose = False
        self.test = False
        self.skip_confirm = False
        self.only_observers = False
        self.app_actions = None
        # When False (default), FilenameMappingDefinition / FiletypesDefinition registries are
        # cleared at the start of each BatchJob.run() so each run reflects only YAML loaded in
        # that run (definitions still merge across config files within the same run). When True,
        # prior runs in the same process keep accumulated definitions (legacy behavior).
        self.persist_definition_caches_across_batch_runs = False
        # Defaults when backup YAML omits these keys (CLI/UI can override via BatchArgs)
        self.backup_overwrite = False
        self.backup_warn_duplicates = False
        self.backup_mapping_will_run_default = True
        self.renamer_mapping_will_run_default = True
        # When True, RENAMER groups and TRASH_REMOVER mappings skip locations
        # whose directory is missing and run on the rest; they still fail when
        # every one of their directories is missing.
        self.skip_missing_locations = False
        # MCP's duplicate_policy for a live run: "cancel" keeps duplicates (the
        # remover only finds and logs them), "remove_all" removes them. None
        # leaves the remover's own confirmation and skip_confirm in charge.
        self.duplicate_policy = None
        # Set from another thread to stop a run in flight. BatchJob checks it
        # before each config, action and mapping, so the mapping in progress
        # finishes first.
        self.cancel_event = threading.Event()
        if configs is not None:
            self.configs = dict(configs)
        else:
            self.configs = {}
        if recache_configs or not self.configs:
            self.setup_configs(recache=True)

    def validate(self):
        if len(self.configs) == 0:
            logger.error(_("No config files found!"))
            raise Exception(LocalizedText("No config files found!"))
        return True

    def override_configs(self, filtered_configs):
        logger.info(f"Overriding configs with filtered set: {list(filtered_configs.keys())}")
        self.configs = dict(filtered_configs)

    def update_config_state(self, config_path, will_run):
        """Update a single config's will_run state without reloading from files."""
        if config_path in self.configs:
            logger.info(f"Updating config state: {config_path} -> {will_run}")
            self.configs[config_path] = will_run

    @staticmethod
    def _config_basename(config_path: str) -> str:
        normalized = config_path.replace("\\", "/")
        if normalized.startswith("configs/"):
            normalized = normalized[len("configs/"):]
        return os.path.basename(normalized)

    @classmethod
    def config_yaml_abs_path(cls, config_path: str) -> str:
        return os.path.join(Config.configs_dir(), cls._config_basename(config_path))

    @classmethod
    def read_will_run_from_file(cls, config_path: str, default: bool = True) -> bool:
        """Read file-level ``will_run`` from a config YAML (default True if absent)."""
        abs_path = cls.config_yaml_abs_path(config_path)
        if not os.path.isfile(abs_path):
            return default
        try:
            with open(abs_path, encoding="utf-8") as handle:
                data = yaml.load(handle, Loader=yaml.FullLoader) or {}
        except yaml.YAMLError as exc:
            logger.warning(f"Could not read will_run from {config_path}: {exc}")
            return default
        if "will_run" not in data:
            return default
        return bool(data["will_run"])

    @classmethod
    def write_will_run_to_file(cls, config_path: str, will_run: bool) -> None:
        """Persist file-level ``will_run`` in the config YAML."""
        abs_path = cls.config_yaml_abs_path(config_path)
        if not os.path.isfile(abs_path):
            logger.warning(f"Cannot write will_run; config file not found: {abs_path}")
            return
        try:
            with open(abs_path, encoding="utf-8") as handle:
                data = yaml.load(handle, Loader=yaml.FullLoader) or {}
            if data.get("will_run") == will_run:
                return
            data["will_run"] = will_run
            with open(abs_path, "w", encoding="utf-8") as handle:
                yaml.safe_dump(data, handle, sort_keys=False, allow_unicode=True)
            logger.info(f"Updated {config_path} will_run -> {will_run}")
        except Exception as exc:
            logger.error(f"Failed to write will_run to {config_path}: {exc}")

    @staticmethod
    def _is_runnable_yaml_name(name: str) -> bool:
        return (
            name.endswith(".yaml")
            and name != "config_example.yaml"
            and not name.startswith("master_config")
        )

    @classmethod
    def discover_runnable_config_paths(cls) -> list[str]:
        """Return sorted ``configs/<name>`` keys for runnable YAML files on disk."""
        configs_dir = Config.configs_dir()
        if not os.path.isdir(configs_dir):
            return []
        return sorted(
            "configs/" + entry.name
            for entry in sorted(os.scandir(configs_dir), key=lambda e: e.name)
            if entry.is_file() and cls._is_runnable_yaml_name(entry.name)
        )

    def setup_configs(self, recache=True):
        if not recache and self.configs:
            return
        self.configs = self.discover_configs_from_disk()
        logger.info(f"Config discovery complete: {len(self.configs)} configs found")

    @classmethod
    def discover_configs_from_disk(cls) -> dict[str, bool]:
        """Discover runnable config paths and each file's ``will_run`` flag."""
        configs_dir = Config.configs_dir()

        new_configs = {
            path: cls.read_will_run_from_file(path)
            for path in cls.discover_runnable_config_paths()
        }

        # master_config is now a defaults layer only — it can override will_run for
        # known configs but cannot prevent discovery of files not listed in it.
        master_config_file = os.path.join(configs_dir, "master_config.yaml")
        if os.path.exists(master_config_file):
            try:
                master_config_yaml = yaml.load(open(master_config_file), Loader=yaml.FullLoader)
                logger.info(f"Applying defaults from master config: {master_config_file}")
                for entry in master_config_yaml.get("configs", []):
                    path = "configs/" + entry["config_file"]
                    if path in new_configs:
                        new_configs[path] = entry.get("will_run", True)
                    else:
                        logger.warning(
                            f"master_config references '{entry['config_file']}' which was not found on disk — skipping"
                        )
            except yaml.YAMLError as e:
                logger.error(f"Error loading master config {master_config_file}: {e}")

        return new_configs

class ActionType(Enum):
    # NOTE action type values must not be changed without also updating the func names of BatchJob
    BACKUP = 'BACKUP'
    RENAMER = 'RENAMER'
    DUPLICATE_REMOVER = 'DUPLICATE_REMOVER'
    DIRECTORY_OBSERVER = 'DIRECTORY_OBSERVER'
    DIRECTORY_FLATTENER = 'DIRECTORY_FLATTENER'
    IMAGE_CATEGORIZER = 'IMAGE_CATEGORIZER'
    NAMED_SUBDIR_COLLECTOR = 'NAMED_SUBDIR_COLLECTOR'
    ARCHIVE_EXTRACTOR = 'ARCHIVE_EXTRACTOR'
    TRASH_REMOVER = 'TRASH_REMOVER'

    def get_varname(self):
        return self.value.lower()

    def __str__(self) -> str:
        return self.value.lower().replace('_', ' ')


class BatchJob:
    # Config keys are ``configs/<name>.yaml``, so they resolve under the app data
    # dir, which is the parent of the default user configs dir.
    BASE_DIR = app_data_dir()

    def __init__(self, args=BatchArgs()):
        logger.info("Initializing new batch job")
        self.cwd = os.getcwd()
        self.args = args
        self.configurations = dict(args.configs)
        self.counts_map = {}
        self.failure_counts_map = {}
        self.app_actions = args.app_actions
        for action_type in ActionType.__members__.values():
            self.counts_map[action_type] = 0
            self.failure_counts_map[action_type] = 0
        # failures holds the translated text shown to the user and stored in job
        # history; _failure_log_messages holds the English text for the log file.
        self.failures = []
        self._failure_log_messages = []
        self.test = args.test
        self.skip_confirm = args.skip_confirm
        self.duplicate_policy = getattr(args, "duplicate_policy", None)
        self.backup_overwrite = args.backup_overwrite
        self.backup_warn_duplicates = args.backup_warn_duplicates
        self.backup_mapping_will_run_default = args.backup_mapping_will_run_default
        self.renamer_mapping_will_run_default = args.renamer_mapping_will_run_default
        self.skip_missing_locations = getattr(args, "skip_missing_locations", False)
        self.cancelled = False
        
        # Progress tracking
        self.total_configs = sum(1 for will_run in self.configurations.values() if will_run)
        self.current_config_index = 0
        self.total_actions = 0
        self.current_action_index = 0
        self.skipped_actions = 0
        
        temp_full_path_example = None
        for config in self.configurations:
            if config.endswith("config_example.yaml"):
                temp_full_path_example = config

        if temp_full_path_example:
            if len(self.configurations) == 1:
                logger.error("Only example config file found - this is not allowed")
                raise Exception(
                    LocalizedText(
                        "Excluded example config file! Please change name of config_example.yaml "
                        "to ensure it is included."
                    )
                )
            del self.configurations[temp_full_path_example]


    def _check_cancelled(self) -> None:
        cancel_event = getattr(self.args, "cancel_event", None)
        if cancel_event is not None and cancel_event.is_set():
            raise BatchCancelled()

    def run(self):
        from refacdir.batch_job_history import begin_batch_job, finish_batch_job

        configs_run = [c for c, will_run in self.configurations.items() if will_run]
        begin_batch_job(configs_run, test=self.test)
        try:
            logger.info("Starting batch job execution")
            if not self.args.persist_definition_caches_across_batch_runs:
                FilenameMappingDefinition.reset_registration_state()
                FiletypesDefinition.reset_registration_state()
                logger.info(
                    "Cleared filename_mapping_functions / filetype_definitions registries for this batch run"
                )
            user_search_funcs.reload(self.app_actions)
            # Count total actions across all configs
            self.total_actions = 0
            for config, will_run in self.configurations.items():
                if not will_run:
                    continue
                with open(os.path.join(BatchJob.BASE_DIR, config), 'r') as f:
                    try:
                        config_wrapper = yaml.load(f, Loader=yaml.FullLoader)
                        if "actions" in config_wrapper:
                            self.total_actions += len(config_wrapper["actions"])
                    except yaml.YAMLError as e:
                        logger.error(f"Error loading config {config}: {e}")
                        continue

            logger.info(f"Total actions to process: {self.total_actions}")
            self.current_config_index = 0
            self.current_action_index = 0
            self.skipped_actions = 0
            
            if self.app_actions:
                self.app_actions.progress_text(_("Starting batch operations..."))
                self.app_actions.progress_bar_update(None, 0.0)

            for config, will_run in self.configurations.items():
                if will_run == False:
                    continue
                self._check_cancelled()
                os.chdir(self.cwd)
                self.current_config_index += 1
                logger.info(f"Processing config {self.current_config_index}/{self.total_configs}: {config}")
                if self.app_actions:
                    self.app_actions.progress_text(_("Processing config {0}/{1}: {2}").format(self.current_config_index, self.total_configs, config))
                self.run_config_file(config)
                
            if self.app_actions:
                if self.skipped_actions > 0:
                    logger.info(_("Batch operations completed with {0} skipped actions").format(self.skipped_actions))
                    self.app_actions.progress_text(_("Batch operations completed (skipped {0} actions)").format(self.skipped_actions))
                else:
                    logger.info(_("Batch operations completed successfully"))
                    self.app_actions.progress_text(_("Batch operations completed"))
                self.app_actions.progress_bar_reset()
                
        except (KeyboardInterrupt, BatchCancelled) as e:
            if isinstance(e, BatchCancelled):
                logger.warning(_("Batch job cancelled"))
            else:
                logger.warning(_("Batch job interrupted by user"))
                print(_("Exiting prematurely at user request..."))
            self.cancelled = True
            if self.app_actions:
                self.app_actions.progress_text(_("Operations cancelled by user"))
                self.app_actions.progress_bar_reset()
        finally:
            finish_batch_job(self.counts_map, self.failures, self.cancelled)
            # Persist any filename-classification results (e.g. is_id) accumulated
            # this run so future sessions skip recomputing them from scratch.
            from refacdir.utils.persistent_pattern_cache import persistent_pattern_cache
            persistent_pattern_cache.flush()

    def run_config_file(self, config):
        logger.info(f"Running config file: {config}")
        with open(os.path.join(BatchJob.BASE_DIR, config), 'r') as f:
            try:
                config_wrapper = yaml.load(f, Loader=yaml.FullLoader)
            except yaml.YAMLError as e:
                self._record_failure(
                    f"Error loading {config}: {e}",
                    _("Config {0} failed to load: {1}").format(config, localized_str(e)),
                )
                return

            if "will_run" in config_wrapper and config_wrapper["will_run"] == False:
                # Safety belt: args.configs is the primary gate in run(); this catches
                # stale YAML if sync failed or the file was edited outside the app.
                logger.info(_("{0} is set to will run = False, skipping...").format(config))
                return

            if "actions" not in config_wrapper:
                self._record_failure(
                    f"Error loading {config}: No actions found in config file!",
                    _("Config {0} failed to load: no actions found in the config file.").format(config),
                )
                return

            # ``run()`` counts actions across configs before calling this method; callers that invoke
            # ``run_config_file`` alone never run that pass, leaving ``total_actions`` at 0 and causing
            # division-by-zero in progress math (e.g. BackupManager span setup in ``run_multi_action``).
            if self.total_actions == 0:
                self.total_actions = max(1, len(config_wrapper["actions"]))

            logger.info(f"Running {len(config_wrapper['actions'])} actions for {config}")

            FilenameMappingDefinition.add_named_functions(Utils.get_from_dict(config_wrapper, "filename_mapping_functions", []))
            FiletypesDefinition.add_named_definitions(Utils.get_from_dict(config_wrapper, "filetype_definitions", []))

            total_actions_in_config = len(config_wrapper["actions"])
            for i in range(len(config_wrapper["actions"])):
                self._check_cancelled()
                action = config_wrapper["actions"][i]
                if not self.run_action(config, action, i):
                    # If action fails, count remaining actions as skipped
                    remaining_actions = total_actions_in_config - (i + 1)
                    self.skipped_actions += remaining_actions
                    logger.warning(_("Config {0} stopped after {1} actions (skipped {2} actions)").format(config, i + 1, remaining_actions))
                    if self.app_actions:
                        self.app_actions.progress_text(_("Config {0}/{1}: {2} stopped after {3} actions (skipped {4} actions)").format(self.current_config_index, self.total_configs, config, i + 1, remaining_actions))
                    return # If we fail to run an action then we stop running the config file
                
                # Update progress after action completes successfully
                self.current_action_index += 1
                if self.app_actions:
                    progress = self.current_action_index / self.total_actions
                    self.app_actions.progress_bar_update(None, progress)

    def _record_failure(self, log_message, display_message):
        logger.error(log_message)
        self._failure_log_messages.append(log_message)
        self.failures.append(display_message)

    def log_results(self):
        logger.info("Logging batch job results")
        # Calculate totals
        total_completed = sum(self.counts_map.values())
        total_skipped = self.skipped_actions
        
        for action_type in ActionType.__members__.values():
            count_action_type = self.counts_map[action_type]
            if count_action_type > 0:
                logger.info(_("{0} {1} job(s) completed").format(count_action_type, action_type))
        if len(self.failures) > 0:
            for action_type in ActionType.__members__.values():
                count_action_type = self.failure_counts_map[action_type]
                if count_action_type > 0:
                    logger.warning(_("{0} {1} job(s) failed").format(count_action_type, action_type))
            for failure in self._failure_log_messages:
                logger.error(failure)
            
            # Call alert if app_actions is available and there are failures
            if self.app_actions:
                if total_completed > 0 and total_skipped > 0:
                    summary = _("{0} completed, {1} skipped.").format(total_completed, total_skipped)
                elif total_completed > 0:
                    summary = _("{0} completed.").format(total_completed)
                elif total_skipped > 0:
                    summary = _("{0} skipped.").format(total_skipped)
                else:
                    summary = None

                message = _("Failures:") + "\n" + "\n".join(self.failures)
                if summary:
                    message = summary + "\n\n" + message

                self.app_actions.alert(_("Batch Operations Failed"), message, "error")
        elif not self.cancelled:
            logger.info(_("All operations completed successfully"))

    def run_action(self, config, action, idx):
        try:
            action_type_string = action["type"]
            action_type = ActionType[action_type_string]
            if self.args.only_observers and ActionType.DIRECTORY_OBSERVER != action_type:
                logger.info(_("{0} - Skipping {1} action").format(config, action_type))
                return True
            if self.app_actions:
                self.app_actions.progress_text(_("Config {0}/{1}: Running {2} action in {3}").format(self.current_config_index, self.total_configs, action_type, config))
            logger.info(f"Running action type: {action_type}")
            if action_type == ActionType.RENAMER:
                return self.run_renamers(config, action["mappings"])
            else:
                return self.run_multi_action(config, action_type, action["mappings"])
        except BatchCancelled:
            raise
        except KeyError as e:
            self._record_failure(
                f"Invalid action configuration in {config} index {idx}: {e}",
                _("Invalid action configuration in {0} at index {1}: {2}").format(config, idx, localized_str(e)),
            )
            return False
        except Exception as e:
            self._record_failure(
                f"Failed to run action index {idx} in {config}: {e}",
                _("Failed to run action at index {0} in {1}: {2}").format(idx, config, localized_str(e)),
            )
            return False

    def run_multi_action(self, config, action_type, actions):
        constructor_func_name = f"construct_{action_type.get_varname()}"
        total_actions = len(actions)
        for action_index, _action in enumerate(actions):
            self._check_cancelled()
            self.counts_map[action_type] += 1
            try:
                constructor_func = getattr(self, constructor_func_name)
                action = constructor_func(_action)
                if isinstance(action, BackupManager):
                    current_action_progress = (self.current_action_index - 1) / self.total_actions
                    next_action_progress = self.current_action_index / self.total_actions
                    span_start = current_action_progress + (next_action_progress - current_action_progress) * (
                        action_index / total_actions
                    )
                    span_end = current_action_progress + (next_action_progress - current_action_progress) * (
                        (action_index + 1) / total_actions
                    )
                    action.progress_start = span_start
                    action.progress_end = span_end
                    action.app_actions = self.app_actions
            except Exception as e:
                self.failure_counts_map[action_type] += 1
                if "name" in _action:
                    name = _action["name"]
                    self._record_failure(
                        f"Error in {config} {action_type} {name}:  {e}",
                        _('Error in {0}, {1} action "{2}": {3}').format(config, action_type, name, localized_str(e)),
                    )
                else:
                    _action_index = self.counts_map[action_type] - 1
                    self._record_failure(
                        f"Error in {config} {action_type} {_action_index}:  {e}",
                        _("Error in {0}, {1} action #{2}: {3}").format(config, action_type, _action_index, localized_str(e)),
                    )
                continue

            # Calculate sub-progress for this action
            if self.app_actions:
                # Calculate progress between current action and next action
                current_action_progress = (self.current_action_index - 1) / self.total_actions
                next_action_progress = self.current_action_index / self.total_actions
                # Interpolate based on which sub-action we're on
                sub_progress = current_action_progress + (next_action_progress - current_action_progress) * (action_index / total_actions)
                self.app_actions.progress_bar_update(None, sub_progress)
                self.app_actions.progress_text(_("Config {0}/{1}: Running {2} {3}/{4} in {5}").format(self.current_config_index, self.total_configs, action_type, action_index + 1, total_actions, config))

            try:
                from refacdir.batch_job_history import recording_context

                with recording_context(
                    config=config,
                    mapping_name=getattr(action, "name", None),
                    action_type=action_type.get_varname(),
                ):
                    action.run()
            except Exception as e:
                self.failure_counts_map[action_type] += 1
                self._record_failure(
                    f"{config} {action_type} {action.name} failed:  {e}",
                    _('{0}: {1} action "{2}" failed: {3}').format(config, action_type, action.name, localized_str(e)),
                )
        return self.failure_counts_map[action_type] == 0

    def run_renamers(self, config, renamers):
        total_renamers = len(renamers)
        for renamer_index, _renamer in enumerate(renamers):
            self._check_cancelled()
            will_run = Utils.get_from_dict(_renamer, "will_run", self.renamer_mapping_will_run_default)
            if not will_run:
                name = _renamer.get("name", renamer_index)
                logger.info(_("{0} - Skipping renamer mapping {1} (will_run=false)").format(config, name))
                continue

            self.counts_map[ActionType.RENAMER] += 1
            try:
                renamer, renamer_function = self.construct_batch_renamer(_renamer)
            except KeyError as e:
                self.failure_counts_map[ActionType.RENAMER] += 1
                if "name" in _renamer:
                    name = _renamer["name"]
                    self._record_failure(
                        f"Error in {config} renamer {name}:  {e}",
                        _('Error in {0}, renamer mapping "{1}": {2}').format(config, name, localized_str(e)),
                    )
                else:
                    rename_index = self.counts_map[ActionType.RENAMER] - 1
                    self._record_failure(
                        f"Error in {config} renamer {rename_index}:  {e}",
                        _("Error in {0}, renamer mapping #{1}: {2}").format(config, rename_index, localized_str(e)),
                    )
                continue

            # Calculate sub-progress for this renamer
            if self.app_actions:
                # Calculate progress between current action and next action
                current_action_progress = (self.current_action_index - 1) / self.total_actions
                next_action_progress = self.current_action_index / self.total_actions
                # Interpolate based on which renamer we're on
                sub_progress = current_action_progress + (next_action_progress - current_action_progress) * (renamer_index / total_renamers)
                self.app_actions.progress_bar_update(None, sub_progress)
                self.app_actions.progress_text(_("Config {0}/{1}: Running renamer mapping {2}/{3} in {4}").format(self.current_config_index, self.total_configs, renamer_index + 1, total_renamers, config))

            try:
                from refacdir.batch_job_history import recording_context

                mapping_name = _renamer.get("name", str(renamer_index))
                with recording_context(config=config, mapping_name=mapping_name, action_type="renamer"):
                    renamer.execute(renamer_function)
            except Exception as e:
                self.failure_counts_map[ActionType.RENAMER] += 1
                self._record_failure(
                    f"{config} renamer {renamer.name} failed:  {e}",
                    _('{0}: renamer mapping "{1}" failed: {2}').format(config, renamer.name, localized_str(e)),
                )
        return self.failure_counts_map[ActionType.RENAMER] == 0

    def construct_duplicate_remover(self, yaml_dict={}):
        """
        Build a DuplicateRemover from a DUPLICATE_REMOVER action's YAML dict.

        Required keys:
          - ``name`` (str)
          - ``source_dirs`` (list): one or more locations — see
            ``Location.construct``. Duplicates are found across ALL of these
            directories together, not independently per directory.

        Optional keys:
          - ``recursive`` (bool, default True)
          - ``select_for_folder_depth`` (bool, default False): keep the copy
            in the most deeply nested directory.
          - ``match_dir`` (bool, default False): only treat files as
            duplicates when they are in the same directory. One copy per
            directory is kept.
          - ``match_name`` (bool, default False): only treat files as
            duplicates when their filenames match too, ignoring case and a
            download index such as " (1)". One copy per filename is kept.
          - ``use_trash`` (bool, default False): move duplicates to the system
            trash; by default they are deleted permanently.
          - ``exclude_dirs`` (list of str, default []): directory paths,
            absolute or relative to a source directory. Plain strings only,
            not location dicts.
          - ``preferred_delete_dirs`` (list of str, default []): paths given
            like ``exclude_dirs``; when a
            duplicate group spans one of these directories and others, the
            copy in a preferred-delete dir is removed first, keeping the
            other(s).
          - ``use_hash_cache`` (bool, default True): cache content hashes
            across runs to avoid re-hashing unchanged files.
          - ``test`` (bool): defaults to the batch-level setting. When true,
            duplicates are found and logged, and nothing is removed.
          - ``skip_confirm`` (bool): defaults to the batch-level setting.
        """
        name = yaml_dict["name"]
        source_dirs = [Location.construct(location).root for location in yaml_dict["source_dirs"]]
        recursive = Utils.get_from_dict(yaml_dict, "recursive", True)
        select_for_folder_depth = Utils.get_from_dict(yaml_dict, "select_for_folder_depth", None)
        exclude_dirs = Utils.get_from_dict(yaml_dict, "exclude_dirs", [])
        preferred_delete_dirs = Utils.get_from_dict(yaml_dict, "preferred_delete_dirs", [])
        use_hash_cache = Utils.get_from_dict(yaml_dict, "use_hash_cache", True)
        match_dir = Utils.get_from_dict(yaml_dict, "match_dir", False)
        match_name = Utils.get_from_dict(yaml_dict, "match_name", False)
        use_trash = Utils.get_from_dict(yaml_dict, "use_trash", False)
        test = Utils.get_from_dict(yaml_dict, "test", self.test)
        skip_confirm = Utils.get_from_dict(yaml_dict, "skip_confirm", self.skip_confirm)
        if not test and self.duplicate_policy == "cancel":
            logger.info(_("Duplicate remover {0}: duplicate_policy is cancel, keeping duplicates").format(name))
            test = True
        logger.info(f"Constructing duplicate remover: {name} with {len(source_dirs)} source directories")
        return DuplicateRemover(
            name,
            source_dirs,
            select_for_folder_depth=select_for_folder_depth,
            recursive=recursive,
            exclude_dirs=exclude_dirs,
            preferred_delete_dirs=preferred_delete_dirs,
            test=test,
            skip_confirm=skip_confirm,
            use_hash_cache=use_hash_cache,
            match_dir=match_dir,
            match_name=match_name,
            use_trash=use_trash,
            app_actions=self.app_actions,
        )

    def construct_batch_renamer(self, yaml_dict={}):
        """
        Build one RENAMER group from its YAML dict — one item of a RENAMER
        action's ``mappings`` list. NOTE: that outer list is a list of
        GROUPS, distinct from the ``mappings`` list *inside* each group
        (a list of pattern rules — see
        ``FilenameMappingDefinition.construct_mappings``). The same word
        means two different things at the two nesting levels.

        Required keys:
          - ``name`` (str): group label, used in logs/history.
          - ``function`` (str): one of "rename_by_ctime", "rename_by_mtime",
            "rename_by_name_hash", "move_files". "rename_by_name_hash"
            shortens a name to its start plus a hash of the whole name, e.g.
            "Invoice_Miller_3f9a1c07be.pdf"; the same name always gives the
            same result.
          - ``mappings`` (list): pattern rules — see
            ``FilenameMappingDefinition.construct_mappings`` for their shape.
          - ``locations`` (list): one or more location entries — see
            ``Location.construct``.

        Optional keys (default to the batch-level setting when omitted):
          - ``test`` (bool): dry run — no files actually touched/renamed.
          - ``skip_confirm`` (bool): skip the interactive confirm prompt.
          - ``recursive`` (bool, default True): scan subdirectories.
          - ``make_dirs`` (bool, default True): create target subdirectories
            for move_files if they don't exist.
          - ``find_unused_filenames`` (bool, default False): on a name
            collision, append a numeric suffix instead of failing.
          - ``will_run`` (bool, default True): NOTE this is read by the
            caller (``BatchJob.run_renamers``), not by this method — when
            false, the whole group is skipped before construction.
        """
        name = yaml_dict["name"]
        mappings = FilenameMappingDefinition.construct_mappings(
            yaml_dict["mappings"],
            tag_optional=BatchRenamer.rename_tag_is_optional(yaml_dict.get("function")),
        )
        locations = [Location.construct(location) for location in yaml_dict["locations"]]
        renamer_function = yaml_dict["function"]
        test = Utils.get_from_dict(yaml_dict, "test", self.test)
        skip_confirm = Utils.get_from_dict(yaml_dict, "skip_confirm", self.skip_confirm)
        recursive = Utils.get_from_dict(yaml_dict, "recursive", True)
        make_dirs = Utils.get_from_dict(yaml_dict, "make_dirs", True)
        find_unused_filenames = Utils.get_from_dict(yaml_dict, "find_unused_filenames", False)
        logger.info(f"Constructing batch renamer: {name} with {len(mappings)} mappings and {len(locations)} locations")
        renamer = BatchRenamer(
            name,
            mappings,
            locations,
            test=test,
            skip_confirm=skip_confirm,
            recursive=recursive,
            make_dirs=make_dirs,
            find_unused_filenames=find_unused_filenames,
            app_actions=self.app_actions,
            skip_missing_locations=self.skip_missing_locations,
        )
        return renamer, renamer_function

    def construct_directory_flattener(self, yaml_dict={}):
        """
        Build a DirectoryFlattener from a DIRECTORY_FLATTENER action's YAML
        dict. Moves every matching file out of nested subdirectories directly
        into ``location``'s root, flattening the tree.

        Required keys:
          - ``name`` (str)
          - ``location`` (required): a SINGLE location (not a list) — see
            ``Location.construct``. This is the directory being flattened.

        Optional keys:
          - ``search_patterns`` (default: matches every file): same pattern
            syntax as one rule's ``search_patterns`` in
            ``FilenameMappingDefinition.construct_mappings``, but given
            directly as a list here rather than nested under a rule dict with
            a rename_tag — flattening doesn't rename, so there's no
            rename_tag to supply.
          - ``test`` / ``skip_confirm``: default to the batch-level setting.
        """
        name = yaml_dict["name"]
        location = Utils.get_from_dict(yaml_dict, "location", None)
        if not location:
            logger.error("No location found for directory flattener config!")
            raise Exception(LocalizedText("No location found for directory flattener config!"))
        search_patterns = Utils.get_from_dict(yaml_dict, "search_patterns", [])
        test = Utils.get_from_dict(yaml_dict, "test", self.test)
        skip_confirm = Utils.get_from_dict(yaml_dict, "skip_confirm", self.skip_confirm)
        logger.info(f"Constructing directory flattener: {name} with {len(search_patterns)} search patterns")
        return DirectoryFlattener(
            name, location, search_patterns, test=test, skip_confirm=skip_confirm, app_actions=self.app_actions
        )

    def construct_backup(self, yaml_dict={}):
        """
        Build a BackupManager from a BACKUP action's YAML dict.

        Required keys:
          - ``name`` (str): manager label, used in logs/history.
          - ``backup_mappings`` (list): one or more mapping dicts, each:
              - ``name`` (str, required)
              - ``source_dir`` (required): a location — see
                ``Location.construct``.
              - ``target_dir`` (required): a location — see
                ``Location.construct``.
              - ``file_types`` (required): see
                ``FiletypesDefinition.get_definitions``.
              - ``mode`` (optional, default "PUSH"): one of the BackupMode
                names — PUSH_AND_REMOVE, PUSH, PUSH_DUPLICATES, MIRROR,
                MIRROR_DUPLICATES. PUSH_AND_REMOVE removes the backed-up
                files from source. Both MIRROR modes delete target files that
                match file_types and no longer exist on source — get
                source_dir/target_dir the right way round. Target files of
                other types are left alone.
              - ``file_mode`` (optional, default "FILES_AND_DIRS"):
                FILES_AND_DIRS or DIRS_ONLY.
              - ``hash_mode`` (optional, default "SHA256"): SHA256 (content
                hash, slower but detects any content change), FILENAME
                (fastest, but a file with the same name and DIFFERENT
                content is treated as unchanged and skipped — a known,
                deliberate tradeoff, not a bug), or FILENAME_AND_PARENT (like
                FILENAME but also keys on the parent directory name).
              - ``exclude_dirs`` / ``exclude_removal_dirs`` (optional,
                default []): lists of locations. exclude_dirs are skipped
                entirely. Files under exclude_removal_dirs are backed up but
                never deleted, neither from source (PUSH_AND_REMOVE) nor from
                target (MIRROR modes).
              - ``will_run`` (optional, default True): skip this one mapping
                without removing it from the config.

        Optional top-level keys (default to the batch-level setting when
        omitted): ``test``, ``skip_confirm``, ``overwrite``,
        ``warn_duplicates``.
        """
        name = yaml_dict["name"]
        test = Utils.get_from_dict(yaml_dict, "test", self.test)
        overwrite = Utils.get_from_dict(yaml_dict, "overwrite", self.backup_overwrite)
        warn_duplicates = Utils.get_from_dict(yaml_dict, "warn_duplicates", self.backup_warn_duplicates)
        skip_confirm = Utils.get_from_dict(yaml_dict, "skip_confirm", self.skip_confirm)
        mappings = []

        for mapping in yaml_dict["backup_mappings"]:
            name = mapping["name"]
            source_dir = Location.construct(mapping["source_dir"]).root
            target_dir = Location.construct(mapping["target_dir"]).root
            will_run = Utils.get_from_dict(mapping, "will_run", self.backup_mapping_will_run_default)
            file_types = FiletypesDefinition.get_definitions(mapping["file_types"])
            mode = _enum_member(BackupMode, mapping, "mode", BackupMode.PUSH)
            file_mode = _enum_member(FileMode, mapping, "file_mode", FileMode.FILES_AND_DIRS)
            hash_mode = _enum_member(HashMode, mapping, "hash_mode", HashMode.SHA256)
            exclude_dirs = [Location.construct(location).root for location in Utils.get_from_dict(mapping, "exclude_dirs", [])]
            exclude_removal_dirs = [Location.construct(location).root for location in Utils.get_from_dict(mapping, "exclude_removal_dirs", [])]
            mappings.append(BackupMapping(name=name, source_dir=source_dir, target_dir=target_dir, file_types=file_types,
                                          mode=mode, file_mode=file_mode, hash_mode=hash_mode,
                                          exclude_dirs=exclude_dirs, exclude_removal_dirs=exclude_removal_dirs, will_run=will_run))

        logger.info(f"Constructing backup manager: {name} with {len(mappings)} backup mappings")
        return BackupManager(
            name,
            mappings=mappings,
            test=test,
            overwrite=overwrite,
            warn_duplicates=warn_duplicates,
            skip_confirm=skip_confirm,
            app_actions=self.app_actions,
        )

    def construct_directory_observer(self, yaml_dict={}):
        """
        Build a DirectoryObserver from a DIRECTORY_OBSERVER action's YAML
        dict. Reports file-type counts per directory; does not move, rename,
        or delete anything.

        Required keys:
          - ``name`` (str)

        Optional keys (default to an empty list; at least one of
        sortable_dirs/extra_dirs/parent_dirs must be set):
          - ``extra_dirs`` (list of locations): directories whose contents
            get counted/reported.
          - ``sortable_dirs`` (list of locations): directories that each hold
            a subdirectory named "_unsorted"; only that subdirectory is
            counted, and it must exist.
          - ``parent_dirs`` (list of locations): directories whose immediate
            subdirectories are each counted and reported separately.
          - ``exclude_dirs`` (list of locations, default [])
          - ``file_types`` (default: a broad built-in media-file-extension
            list) — see ``FiletypesDefinition.get_definitions`` for the
            field's syntax.
        """
        name = yaml_dict["name"]
        sortable_dirs = [Location.construct(location).root for location in Utils.get_from_dict(yaml_dict, "sortable_dirs", [])]
        extra_dirs = [Location.construct(location).root for location in Utils.get_from_dict(yaml_dict, "extra_dirs", [])]
        parent_dirs = [Location.construct(location).root for location in Utils.get_from_dict(yaml_dict, "parent_dirs", [])]
        exclude_dirs = [Location.construct(location).root for location in Utils.get_from_dict(yaml_dict, "exclude_dirs", [])]
        file_types = FiletypesDefinition.get_definitions(Utils.get_from_dict(yaml_dict, "file_types", media_file_types))
        logger.info(f"Constructing directory observer: {name} with {len(sortable_dirs)} sortable dirs, {len(extra_dirs)} extra dirs, {len(parent_dirs)} parent dirs")
        return DirectoryObserver(name, sortable_dirs=sortable_dirs, extra_dirs=extra_dirs, parent_dirs=parent_dirs, exclude_dirs=exclude_dirs, file_types=file_types)

    def construct_image_categorizer(self, yaml_dict={}):
        """
        Build an ImageCategorizer from an IMAGE_CATEGORIZER action's YAML
        dict. Requires Weidr (``weidr_loc`` in the JSON config) for the CLIP
        model.

        This action type has no entry in
        ``refacdir/llm/config_schema.py``'s SUPPORTED_ACTION_CONSTRUCTORS, so
        this docstring is not consumed as an LLM-facing schema description
        and does not attempt to be one.
        """
        name = yaml_dict["name"]
        test = Utils.get_from_dict(yaml_dict, "test", self.test)
        skip_confirm = Utils.get_from_dict(yaml_dict, "skip_confirm", self.skip_confirm)
        source_dir = Location.construct(yaml_dict["source_dir"]).root
        file_types = FiletypesDefinition.get_definitions(Utils.get_from_dict(yaml_dict, "file_types", [".png", ".jpg", ".jpeg"]))
        exclude_dirs = [Location.construct(location).root for location in Utils.get_from_dict(yaml_dict, "exclude_dirs", [])]
        categories = Utils.get_from_dict(yaml_dict, "categories", [])
        recursive = Utils.get_from_dict(yaml_dict, "recursive", True)
        logger.info(f"Constructing image categorizer: {name} with {len(categories)} categories and {len(file_types)} file types")
        return ImageCategorizer(
            name,
            test=test,
            source_dir=source_dir,
            exclude_dirs=exclude_dirs,
            file_types=file_types,
            categories=categories,
            skip_confirm=skip_confirm,
            recursive=recursive,
            app_actions=self.app_actions,
        )

    def construct_named_subdir_collector(self, yaml_dict={}):
        """
        Build a NamedSubdirCollector from a NAMED_SUBDIR_COLLECTOR action's
        YAML dict. Collects files from subdirectories under ``root`` whose
        name matches one of ``subdir_names`` into a single top-level
        directory of that same name directly under ``root`` — e.g. files in
        "root/x/A" and "root/y/A" move to "root/A", for each name in
        subdir_names.

        Required keys:
          - ``name`` (str)
          - ``root`` (required): a single location — see
            ``Location.construct``.
          - ``subdir_names`` (required, non-empty): a list of subdirectory
            names to collect (may also be given as a YAML-flavored string —
            comma- or newline "- item"-separated — see
            ``Utils.parse_yamlish_list``).

        Optional keys:
          - ``test`` / ``skip_confirm``: default to the batch-level setting.
          - ``clear_sources`` (bool, default True): remove the now-empty
            source subdirectories after collecting.
          - ``subdir_depth`` (int, default 1): how many directories lie
            between ``root`` and a matching subdirectory, exactly: 1 matches
            only "root/<any>/A", 2 only "root/<any>/<any>/A". Use -1 for any
            depth.
        """
        name = yaml_dict["name"]
        root = Location.construct(yaml_dict["root"]).root
        subdir_names = Utils.parse_yamlish_list(yaml_dict["subdir_names"])
        if len(subdir_names) == 0:
            raise Exception(LocalizedText("named_subdir_collector mapping requires a non-empty subdir_names list"))
        test = Utils.get_from_dict(yaml_dict, "test", self.test)
        skip_confirm = Utils.get_from_dict(yaml_dict, "skip_confirm", self.skip_confirm)
        clear_sources = Utils.get_from_dict(yaml_dict, "clear_sources", True)
        subdir_depth = int(Utils.get_from_dict(yaml_dict, "subdir_depth", 1))
        logger.info(
            f"Constructing named subdir collector: {name} at {root} for labels {subdir_names}"
        )
        return NamedSubdirCollector(
            name,
            root,
            subdir_names,
            test=test,
            skip_confirm=skip_confirm,
            clear_sources=clear_sources,
            subdir_depth=subdir_depth,
            app_actions=self.app_actions,
        )

    def construct_archive_extractor(self, yaml_dict={}):
        """
        Build an ArchiveExtractor from an ARCHIVE_EXTRACTOR action's YAML dict.
        Finds ZIP archives whose filename matches a pattern under ``search_dir``
        and extracts their contents into ``target_dir``, merging any number of
        archives into that one place.

        Required keys:
          - ``name`` (str)
          - ``search_dir`` (required): a single location searched for archives
            — see ``Location.construct``.
          - ``target_dir`` (required): a single location extracted files are
            written to — see ``Location.construct``. Created if missing, and
            always excluded from the search, so a file extracted by an earlier
            run is never picked up as input by a later one. It may not be
            ``search_dir`` itself, nor an ancestor of it.

        Optional keys:
          - ``pattern`` (str, default ``"*.zip"``): fnmatch pattern tested
            against each archive's filename, e.g. ``"report_*.zip"`` or
            ``"data_?.zip"``. Only ``.zip`` files are considered either way.
          - ``recursive`` (bool, default True): search subdirectories of
            ``search_dir`` too.
          - ``normalise`` (bool, default True): NFKC-normalise filename and
            pattern before matching, so a name holding a non-breaking space or
            a decomposed accent still matches a pattern typed plainly.
          - ``preserve_structure`` (bool, default False): keep each archive's
            internal folders, under ``target_dir/<archive stem>/``. Left False,
            files are written flat into ``target_dir`` and a name collision
            takes the source archive's stem (then a counter) as a suffix.
          - ``delete_sources`` (bool, default True): send an archive to the
            trash once every member of it extracted successfully. An archive
            with any failed member is kept. Set False to keep every archive.
          - ``test`` / ``skip_confirm``: default to the batch-level setting.
        """
        name = yaml_dict["name"]
        search_dir = Location.construct(yaml_dict["search_dir"]).root
        target_dir = Location.construct(yaml_dict["target_dir"]).root
        pattern = Utils.get_from_dict(yaml_dict, "pattern", "*.zip")
        recursive = Utils.get_from_dict(yaml_dict, "recursive", True)
        normalise = Utils.get_from_dict(yaml_dict, "normalise", True)
        preserve_structure = Utils.get_from_dict(yaml_dict, "preserve_structure", False)
        delete_sources = Utils.get_from_dict(yaml_dict, "delete_sources", True)
        test = Utils.get_from_dict(yaml_dict, "test", self.test)
        skip_confirm = Utils.get_from_dict(yaml_dict, "skip_confirm", self.skip_confirm)
        logger.info(
            f"Constructing archive extractor: {name} from {search_dir} into {target_dir}"
        )
        return ArchiveExtractor(
            name,
            search_dir,
            target_dir,
            pattern=pattern,
            recursive=recursive,
            normalise=normalise,
            preserve_structure=preserve_structure,
            delete_sources=delete_sources,
            test=test,
            skip_confirm=skip_confirm,
            app_actions=self.app_actions,
        )





    def construct_trash_remover(self, yaml_dict={}):
        """
        Build a TrashRemover from a TRASH_REMOVER action's YAML dict. Empties
        the given trash directories: their contents are removed, the
        directories themselves are kept.

        Required keys:
          - ``name`` (str)
          - ``directories`` (list): one or more locations — see
            ``Location.construct``. ``exclude_dirs`` entries are kept with
            their contents. Required unless ``empty_system_trash`` is true.
            Refused when a directory is a drive root, the home directory or
            one of its parents, a system directory, or this application's
            own data, config or install directory, and when two of them
            overlap.

        Optional keys:
          - ``delete_mode`` (str, default ``"permanent"``): ``"permanent"``
            deletes for good; ``"system_trash"`` moves entries to the
            operating system's trash instead.
          - ``remove_subdirectories`` (bool, default True): also remove
            subdirectories once emptied. False removes files only and keeps
            the directory tree.
          - ``older_than_days`` (number, default none): only remove entries
            whose modification time is at least this many days old. A
            subdirectory is removed only if everything in it was removed and
            it is old enough itself.
          - ``patterns`` (list of str, default: every file): fnmatch patterns,
            case-insensitive, tested against file names, e.g. ``"*.tmp"``.
          - ``empty_system_trash`` (bool, default False): also empty the
            current user's operating-system trash, whole (``older_than_days``
            and ``patterns`` do not apply to it).
          - ``max_entries`` (int) / ``max_total_size`` (bytes, or a string
            such as ``"5GB"``): fail without removing anything when the
            planned removal is larger than this.
          - ``will_run`` (bool, default True): skip this mapping when false.
          - ``test`` / ``skip_confirm``: default to the batch-level setting.
        """
        name = yaml_dict["name"]
        directories = [Location.construct(d) for d in (yaml_dict.get("directories") or [])]
        test = Utils.get_from_dict(yaml_dict, "test", self.test)
        skip_confirm = Utils.get_from_dict(yaml_dict, "skip_confirm", self.skip_confirm)
        logger.info(f"Constructing trash remover: {name} with {len(directories)} directories")
        return TrashRemover(
            name,
            directories,
            delete_mode=Utils.get_from_dict(yaml_dict, "delete_mode", "permanent"),
            remove_subdirectories=Utils.get_from_dict(yaml_dict, "remove_subdirectories", True),
            older_than_days=yaml_dict.get("older_than_days"),
            patterns=yaml_dict.get("patterns"),
            empty_system_trash=Utils.get_from_dict(yaml_dict, "empty_system_trash", False),
            max_entries=yaml_dict.get("max_entries"),
            max_total_size=yaml_dict.get("max_total_size"),
            will_run=Utils.get_from_dict(yaml_dict, "will_run", True),
            test=test,
            skip_confirm=skip_confirm,
            skip_missing_locations=self.skip_missing_locations,
            cancel_event=getattr(self.args, "cancel_event", None),
            app_actions=self.app_actions,
        )
