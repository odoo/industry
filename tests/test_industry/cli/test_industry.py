import ast
import collections
import contextlib
import csv
import logging
import operator
import optparse
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import NamedTuple

from odoo import sql_db
from odoo.cli.command import Command
from odoo.modules import db
from odoo.modules.registry import Registry
from odoo.service import server
from odoo.tools import config

from odoo import api
from odoo.addons.base_automation.models import base_automation

sys.path.append(pathlib.Path(__file__).parent.parent.parent.parent.as_posix())
import utils

_logger = logging.getLogger(__name__)

ROOT_PATH = pathlib.Path(__file__).parent.parent.parent.parent


def job_log_level(status, duration):
    return (logging.ERROR if status != 'done'
        else logging.WARNING if duration > 10
        else logging.INFO if duration > 1
        else logging.DEBUG)


base_automation.job_log_level = job_log_level


def get_industry_db_name(industry_module):
    with open(utils.IndustryUtils().get_manifest(industry_module), encoding="utf-8") as f:
        display_name = ast.literal_eval(f.read()).get('name') or industry_module
    db_name = re.sub(r'[^a-zA-Z0-9]+', '_', display_name).strip('_') or industry_module
    return db_name


def duplicate(db_original_name, db_name):
    _logger.info("Duplicate database `%s` to `%s`.", db_original_name, db_name)
    subprocess.run(["createdb", db_name, "-T", db_original_name], check=True)

    from_fs = config.filestore(db_original_name)
    to_fs = config.filestore(db_name)
    if os.path.exists(from_fs) and not os.path.exists(to_fs):
        shutil.copytree(from_fs, to_fs, dirs_exist_ok=True)


# ---------------------------------------------------------------------------
# Test timing (--test-timing)
#
# The main metric is the CPU time of the Odoo process: unlike the wall-clock
# time, it does not grow while the process waits for a busy machine, the
# database or the browser. It does not count the CPU spent by PostgreSQL or
# Chrome themselves, hence the query count next to it.
# ---------------------------------------------------------------------------

class Stat(NamedTuple):
    """``odoo.tests.result.Stat`` with the CPU time added."""
    time: float = 0.0
    queries: int = 0
    cpu: float = 0.0

    @classmethod
    def now(cls):
        return cls(time.monotonic(), sql_db.sql_counter, time.process_time())

    def __add__(self, other):
        if other == 0:  # sum()
            return self
        if not isinstance(other, Stat):
            return NotImplemented
        return Stat(*map(operator.add, self, other))

    __radd__ = __add__

    def __sub__(self, other):
        return Stat(*map(operator.sub, self, other))


def record_test_cpu_time():
    """Make ``OdooTestResult`` record the CPU time of every test (and
    setUpClass/tearDownClass) in its ``stats``, next to the wall-clock time
    and the query count it records already."""
    from odoo.tests import result  # noqa: PLC0415

    # OdooTestResult only records stats when this logger is enabled
    if not result.stats_logger.isEnabledFor(logging.INFO):
        result.stats_logger.setLevel(logging.INFO)

    cls = result.OdooTestResult
    if getattr(cls, '_records_cpu_time', False):
        return
    cls._records_cpu_time = True
    # result.py creates its stats with its global Stat: same fields, plus cpu
    result.Stat = Stat
    start_test, stop_test, collect_stats = cls.startTest, cls.stopTest, cls.collectStats

    def startTest(self, test):
        start_test(self, test)
        self.cpu_start = time.process_time()

    def stopTest(self, test):
        cpu = time.process_time() - self.cpu_start
        stop_test(self, test)
        if (stat := self.stats.get(test.id())) is not None:
            self.stats[test.id()] = stat._replace(cpu=cpu)

    @contextlib.contextmanager
    def collectStats(self, test_id):
        cpu_start = time.process_time()
        with collect_stats(self, test_id):
            yield
        stat = self.stats[test_id]
        self.stats[test_id] = stat._replace(cpu=stat.cpu + time.process_time() - cpu_start)

    cls.startTest, cls.stopTest, cls.collectStats = startTest, stopTest, collectStats


def _module_of(test_id):
    # odoo.addons.<module>.tests.<file>.<Class>.<method>
    parts = test_id.split('.')
    return parts[2] if test_id.startswith('odoo.addons.') and len(parts) > 2 else parts[0]


def _duration(stat):
    return f"cpu {stat.cpu:8.2f}s (wall {stat.time:8.2f}s)"


def _slowest_tests(timings):
    """``(industry, test_id, Stat)`` of every test, most CPU time first."""
    return sorted(
        ((industry, test_id, stat) for industry, timing in timings.items() for test_id, stat in timing['stats'].items()),
        key=lambda test: test[2].cpu,
        reverse=True,
    )


def _shared_tests(timings):
    """Tests run in more than one industry (``test_generic``...), each with
    ``(total Stat, {industry: Stat})``, most total CPU time first."""
    runs = collections.defaultdict(dict)
    for industry, timing in timings.items():
        for test_id, stat in timing['stats'].items():
            runs[test_id][industry] = stat
    shared = {test_id: (sum(per_industry.values(), Stat()), per_industry) for test_id, per_industry in runs.items() if len(per_industry) > 1}
    return sorted(shared.items(), key=lambda item: item[1][0].cpu, reverse=True)


def format_timings(timings, top):
    """Summary of ``timings``: {industry: {'install': Stat or None (not
    installed by this run), 'tests': Stat, 'stats': {test_id: Stat}}}."""
    lines = ['Industry test timing summary (CPU time of the Odoo process, wall-clock time in parentheses):']
    has_install = any(timing['install'] for timing in timings.values())

    def head(name, install, tests, count):
        if install:
            install = f"install: {_duration(install)}  "
        elif has_install:
            install = ' ' * len(f"install: {_duration(Stat())}  ")
        else:
            install = ''
        return f"  {name:<40} {install}tests: {_duration(tests)}  ({count} tests)"

    for industry, timing in sorted(timings.items(), key=lambda item: -item[1]['tests'].cpu):
        per_module = collections.defaultdict(Stat)
        counts = collections.Counter()
        for test_id, stat in timing['stats'].items():
            module = _module_of(test_id)
            per_module[module] += stat
            counts[module] += 1
        lines.append(head(industry, timing['install'], timing['tests'], len(timing['stats'])))
        lines.extend(
            f"      {module:<36} {counts[module]:4d} tests  {_duration(stat)}"
            for module, stat in sorted(per_module.items())
        )
    if len(timings) > 1:
        values = timings.values()
        lines.append(head(
            'TOTAL',
            sum((timing['install'] for timing in values if timing['install']), Stat()) if has_install else None,
            sum((timing['tests'] for timing in values), Stat()),
            sum(len(timing['stats']) for timing in values),
        ))
    shared = _shared_tests(timings)
    if shared:
        lines.append(f'Tests run in several industries ({len(shared)} tests, CPU time summed over the industries):')
        per_module = collections.defaultdict(list)
        for test_id, (total, per_industry) in shared:
            per_module[_module_of(test_id)].append((test_id, total, per_industry))
        for module, tests in sorted(per_module.items(), key=lambda item: -sum(test[1].cpu for test in item[1])):
            total = sum((test[1] for test in tests), Stat())
            lines.append(f"  {module:<40} {len(tests):4d} tests  total: {_duration(total)}")
            for test_id, total, per_industry in tests:
                slowest_industry, slowest = max(per_industry.items(), key=lambda item: item[1].cpu)
                lines.append(
                    f"      {total.cpu:8.2f}s total  {total.cpu / len(per_industry):7.2f}s avg  "
                    f"{slowest.cpu:7.2f}s max [{slowest_industry}]  {len(per_industry):3d} industries  "
                    f"{test_id.removeprefix('odoo.addons.')}"
                )
    shared_ids = {test_id for test_id, _ in shared}
    slowest = [test for test in _slowest_tests(timings) if test[1] not in shared_ids][:top]
    if slowest:
        lines.append(f'Slowest {len(slowest)} industry-specific tests (CPU time):')
        lines.extend(
            f"  {_duration(stat)} {stat.queries:7d} queries  [{industry}] {test_id}"
            for industry, test_id, stat in slowest
        )
    return lines


def write_timings_csv(path, timings):
    with open(path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['industry', 'test', 'cpu', 'wall', 'queries'])
        for industry, test_id, stat in _slowest_tests(timings):
            writer.writerow([industry, test_id, f'{stat.cpu:.3f}', f'{stat.time:.3f}', stat.queries])


class Test_Industry(Command):
    def run(self, args):
        parser = config.parser
        group = optparse.OptionGroup(parser, "Industry Configuration")
        group.add_option('--all', dest='all', action='store_true', help='Install all industry modules found in the industry folder')
        group.add_option('--industries', dest='industries', help='List of industry modules to install')
        group.add_option('--singledb', dest='singledb', action='store_true', help='Load every industry module in the database given by -d instead of a copy of it per module; when testing, the modules already installed in it are not loaded again')
        group.add_option('--drop-if-exists', dest='drop_if_exists', action='store_true', help='Dropdb if it already exists')
        group.add_option('--industry-demo', dest='industry_demo', action='store_true', help='Load industry modules with demo data')
        group.add_option('--test-timing', dest='test_timing', action='store_true', help='Log a summary of the CPU and wall-clock time of the install and of every test at the end')
        group.add_option('--test-timing-top', dest='test_timing_top', type='int', help='Number of slowest tests listed in the timing summary (default: 20, 0 to disable)')
        group.add_option('--test-timing-csv', dest='test_timing_csv', help='Also write the time of every test to this CSV file (implies --test-timing)')

        parser.add_option_group(group)
        config.parse_config(['--no-http'] + args, setup_logging=True)
        if config.get('all'):
            industry_modules = sorted([p.name for p in (ROOT_PATH).iterdir() if p.is_dir() and (p / '__manifest__.py').exists()])
        else:
            industry_modules = (config['industries'] or '').split(',')
        if not industry_modules:
            raise ValueError("You must provide industry modules to install using --industries=industry_module or use --all")
        config['init'] = []
        test_enable = config['test_enable']
        config['test_enable'] = False
        test_tags = config['test_tags']
        if test_tags == "+standard" and test_enable:
            test_tags = None
        config['test_tags'] = ''
        os.environ['ODOO_REGISTRY_LRU_SIZE'] = str(1)  # don't keep all registry in memory, and ensure a single registry when running tests

        test_timing = bool(test_enable and (config.get('test_timing') or config.get('test_timing_csv')))
        if test_timing:
            record_test_cpu_time()
        timings = {}
        failed = False

        init_db = config["db_name"][0]
        registry = None

        if test_enable:
            from odoo.tests.result import OdooTestResult  # noqa: PLC0415

        for industry_module in industry_modules:
            try:
                install = True
                target_db = str(init_db)
                if not config.get('singledb'):
                    target_db += '-' + get_industry_db_name(industry_module)
                    if db.exist(target_db):
                        if config.get('drop_if_exists'):
                            db.drop(target_db)
                        elif test_enable:
                            _logger.info('Database %s already exists, skipping industry module install%s', target_db, industry_module)
                            install = False
                        else:
                            raise ValueError(f"Database {target_db} already exists, use --drop-if-exists to drop it before installing the industry module {industry_module}")
                    if install:
                        duplicate(init_db, target_db)
                threading.current_thread().dbname = target_db
                install_start = Stat.now()
                registry = Registry(target_db)
                if install:
                    with registry.cursor() as cr:
                        env = api.Environment(cr, api.SUPERUSER_ID, {})
                        if config.get('singledb') and test_enable and env['ir.module.module']._get(industry_module).state == 'installed':
                            _logger.info('Industry module %s is already installed in database %s, skipping its install', industry_module, target_db)
                            install = False
                        else:
                            with_demo = config.get('industry_demo') or config['with_demo']
                            _logger.info('Loading module %s into database %s %s', industry_module, target_db, with_demo and 'with demo data' or '')
                            zip_content = utils.IndustryUtils().get_zip(industry_module)
                            env['ir.module.module'].with_context(data_module=True)._import_zipfile(zip_content, force=False, with_demo=with_demo)
                            env.cr.commit()
                install_stat = Stat.now() - install_start if install else None
                if test_enable:
                    try:
                        config['test_enable'] = True
                        registry._assertion_report = OdooTestResult()
                        test_modules = ['test_generic']
                        test_industry_name = f'test_{industry_module}'
                        if (ROOT_PATH / "tests" / test_industry_name).exists():
                            test_modules.append(test_industry_name)
                        with registry.cursor() as cr:
                            env = api.Environment(cr, api.SUPERUSER_ID, {})
                            modules = env['ir.module.module'].search([('name', 'in', test_modules), ('state', '!=', 'installed')])
                            if modules:
                                modules.button_immediate_install()
                        if test_tags:
                            config['test_tags'] = test_tags
                        else:
                            config['test_tags'] = ','.join([f"/{module}" for module in test_modules])

                        config['db_name'] = target_db
                        threading.current_thread()._testing_industry_module = industry_module
                        _logger.info('Running tests for industry module %s in database %s', industry_module, target_db)
                        test_start = Stat.now()
                        if server.start(preload=[target_db], stop=True):
                            failed = True
                        if test_timing:
                            # preloading replaces the registry (and its test report)
                            report = Registry(target_db)._assertion_report
                            timings[industry_module] = {
                                'install': install_stat,
                                'tests': Stat.now() - test_start,
                                'stats': dict(report.stats) if report else {},
                            }
                    finally:
                        config['test_enable'] = False
                        config['test_tags'] = ''
                        config['init'] = []
            except Exception:
                failed = True
                _logger.exception('Error while installing industry module %s', industry_module)

        if timings:
            _logger.info('\n'.join(format_timings(timings, 20 if config.get('test_timing_top') is None else config['test_timing_top'])))
            if config.get('test_timing_csv'):
                write_timings_csv(config['test_timing_csv'], timings)
                _logger.info('Industry test timings written to %s', config['test_timing_csv'])
        if failed:
            sys.exit(1)
