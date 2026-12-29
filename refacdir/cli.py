"""The command line interface."""
import getopt
import sys

from refacdir.batch import BatchArgs, BatchJob
from refacdir.utils.translations import _
from refacdir.utils.utils import Utils


def _help_text():
    return _(
        """Edit configuration YAML files in configs directory to configure file management batch actions.

Once desired configurations are set, run with:
python run.py [args]

    -h, --help
        Print this help text

    -v, --verbose
        Run in verbose mode

    -t, --test
        Run file management actions in test mode, without taking any action

    -s, --skip-confirm
        Run file management actions without confirming

        --configs
        Specify comma-separated list of config files to run

    -o, --only-observers
        Load configs but only run any Directory Observer actions defined in them

    --persist-definition-caches
        Keep filename_mapping_functions / filetype_definitions registries across batch runs
        in the same process (default is to clear them at each run for a clean YAML-only view)

    --skip-missing-locations
        Let renamer and trash remover mappings skip directories that are not found and run
        on the others (a mapping still fails if none of its directories are found)
"""
    )


def run_batch(args):
    """Run one batch to completion."""
    batch_job = BatchJob(args)
    batch_job.run()
    batch_job.log_results()


def main():
    """Run a batch as the command line arguments say."""
    batch_args = BatchArgs()

    try:
        opts, args = getopt.getopt(sys.argv[1:], ":hstvo", [
                "help",
                "verbose",
                "test",
                "skip-confirm",
                "only-observers",
                "configs=",
                "persist-definition-caches",
                "skip-missing-locations",
                ])
    except getopt.GetoptError as err:
        # print help information and exit:
        print(err)  # will print something like "option -a not recognized"
        print(_help_text())
        sys.exit(2)

    for o, a in opts:
        # basic options
        if o in ("-h", "--help"):
            print(_help_text())
            sys.exit()
        elif o in ("-v", "--verbose"):
            batch_args.verbose = True
        elif o in ("-t", "--test"):
            batch_args.test = True
        elif o in ("-s", "--skip-confirm"):
            batch_args.skip_confirm = True
        elif o in ("-c", "--configs"):
            string_list = a.strip()
            if string_list == "":
                raise Exception(_("Expected config file paths list not found"))
            try:
                config_list = Utils.get_list_from_string(string_list)
                batch_args.configs = {
                    str(path).strip(): True
                    for path in config_list
                    if str(path).strip()
                }
            except Exception as e:
                raise Exception(_("Invalid config list provided: {0}").format(e))
        elif o in ("-o", "--only-observers"):
            batch_args.only_observers = True
        elif o == "--persist-definition-caches":
            batch_args.persist_definition_caches_across_batch_runs = True
        elif o == "--skip-missing-locations":
            batch_args.skip_missing_locations = True

    run_batch(batch_args)
