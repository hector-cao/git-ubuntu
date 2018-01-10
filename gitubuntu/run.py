import functools
import logging
import os
import shutil
import subprocess


def quoted_cmd(args):
    ret = []
    needs_single = '!$(`"\n'
    needs_double = " *&'"
    for arg in args:
        singles = [i for i in needs_single if i in arg]
        doubles = [i for i in needs_double if i in arg]
        if len(singles) + len(doubles) == 0:
            ret.append(arg)
            continue
        if len(singles):
           arg.replace("'", "'\\''")
           ret.append("'%s'" % arg)
        else:
           ret.append('"%s"' % arg)
    return ' '.join(ret)


def runq(*args, **kwargs):
    kwargs.update({
        'stdout': subprocess.DEVNULL,
        'stderr': subprocess.DEVNULL,
        'verbose_on_failure': False,
    })
    return run(*args, **kwargs)


def run(
    args,
    env=None,
    check=True,
    shell=False,
    input=None,
    stderr=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stdin=subprocess.DEVNULL,
    verbose_on_failure=True,
    rcs=None,
    decode=True,
):
    rcs = rcs or []
    if shell:
        if isinstance(args, str):
            pcmd = quoted_cmd(["sh", '-c', args])
        else:
            pcmd = quoted_cmd(["sh", '-c'] + args)
    else:
        pcmd = quoted_cmd(args)

    try:
        logging.debug("Executing: %s", pcmd)
        if input:
            cp = subprocess.run(
                args, env=env, check=check, shell=shell,
                input=input,
                stdout=stdout, stderr=stderr)
        else:
            cp = subprocess.run(
                args, env=env, check=check, shell=shell,
                stdout=stdout, stderr=stderr, stdin=stdin)
        ret = cp
    except subprocess.CalledProcessError as e:
        not_captured = "[Not captured]\n"
        out = not_captured
        err = not_captured
        if stdout is subprocess.PIPE:
            out = e.stdout.decode(errors='replace')
        if stderr is subprocess.PIPE:
            err = e.stderr.decode(errors='replace')
        if e.returncode not in rcs:
            if verbose_on_failure:
                logging.error("Command exited %d: %s", e.returncode, pcmd)
                logging.error(
                    "stdout: %s",
                    out.replace("\n", "\n  "),
                )
                logging.error(
                    "stderr: %s",
                    err.replace("\n", "\n  "),
                )
            raise e
        ret = e
        pass

    if decode:
        return (
            decode_binary(ret.stdout),
            decode_binary(ret.stderr),
        )
    else:
        return (ret.stdout, ret.stderr)

def decode_binary(binary, verbose=True):
    try:
        return binary if binary is None else binary.decode('utf-8')
    except UnicodeDecodeError as e:
        if verbose:
            logging.warning("Failed to decode blob: %s", e)
            logging.warning("blob=%s", binary.decode(errors='replace'))
        return binary.decode('utf-8', errors='replace')

def get_cmd_in_origpath(cmd):
    return shutil.which(
        cmd,
        path=os.getenv(
            'ORIG_PATH',
            os.getenv('PATH', os.defpath),
        ),
    )

@functools.lru_cache()
def _lxc_abspath():
    orig_lxc = get_cmd_in_origpath('lxc')
    if orig_lxc:
        return orig_lxc
    raise RuntimeError("Unable to find a lxc binary, is it installed?")


def run_lxc(args, env=None, **kwargs):
    cmd = [_lxc_abspath()] + args
    # lxd assumes that if SNAP is set in the environment, that it is
    # running as a snap. That is not necessarily true when git-ubuntu is
    # the snapped application. So unset SNAP before we exec.
    # LP: #1741949
    # This can be dropped if https://github.com/lxc/lxd/issues/4183 is
    # resolved.
    if env:
        env_unset_SNAP = env.copy()
    else:
        env_unset_SNAP = os.environ.copy()
    try:
        del env_unset_SNAP['SNAP']
    except KeyError:
        pass

    return run(cmd, env=env_unset_SNAP, **kwargs)

def run_quilt(args, env=None, **kwargs):
    """execute quilt without reading any configuration files

    Params:
    args: A list of string arguments to pass to quilt.
    env: A namespace object to use as the environment. If not specified,
    the calling environment is inherited.
    kwargs: passed directly to run().

    Returns:
    A tuple of stdout, stderr from the quilt process.
    Raises a subprocess.CalledProcessError exception on error.
    """
    cmd = ['quilt', '--quiltrc', '-'] + args
    return run(cmd, env=env, **kwargs)

def run_gbp(args, env=None, **kwargs):
    """execute gbp without reading any configuration files

    Params:
    args: A list of string arguments to pass to gbp.
    env: A namespace object to use as the environment. If not specified,
    the calling environment is inherited.
    kwargs: passed directly to run().

    Returns:
    A tuple of stdout, stderr from the gbp process.
    Raises a subprocess.CalledProcessError exception on error.
    """
    cmd = ['gbp'] + args
    if env:
        env_no_gbp_conf = env.copy()
    else:
        env_no_gbp_conf = os.environ.copy()
    env_no_gbp_conf['GBP_CONF_FILES'] = '/dev/null'

    return run(cmd, env=env_no_gbp_conf, **kwargs)
