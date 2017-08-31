import logging
import os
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


def _find_in_path(exe):
    for p in os.getenv("PATH", "/usr/bin:/bin"):
        path = os.path.join(p, exe)
        if os.path.exists(path):
            return path
    return exe


def runq(*args, **kwargs):
    kwargs.update({
        'stdout': subprocess.DEVNULL,
        'stderr': subprocess.DEVNULL,
        'verbose_on_failure': False,
    })
    return run(*args, **kwargs)


def run(args, env=None, check=True, shell=False,
    input=None,
    stderr=subprocess.PIPE, stdout=subprocess.PIPE,
    stdin=subprocess.DEVNULL, verbose_on_failure=True, rcs=[]
):
    if isinstance(args, str):
        cmd, _args = args.split(maxsplit=1)
        _args = _args.split()
    else:
        cmd = args[0]
        _args = args[1:]
    if not cmd.startswith('/'):
        cmd = _find_in_path(cmd)

    args = [cmd] + _args

    if shell:
        pcmd = quoted_cmd(["sh", '-c'] + args)
    else:
        pcmd = quoted_cmd(args)

    try:
        logging.debug("Executing: %s", pcmd)
        if input:
            return subprocess.run(
                args, env=env, check=check, shell=shell,
                input=input,
                stdout=stdout, stderr=stderr)
        else:
            return subprocess.run(
                args, env=env, check=check, shell=shell,
                stdout=stdout, stderr=stderr, stdin=stdin)
    except subprocess.CalledProcessError as e:
        not_captured = "[Not captured]\n"
        err = not_captured
        out = not_captured
        if stderr is subprocess.PIPE:
            err = e.stderr.decode(errors="replace")
        if stdout is subprocess.PIPE:
            out = e.stdout.decode(errors="replace")
        if verbose_on_failure and e.returncode not in rcs:
            logging.error("Command exited %d: %s", e.returncode, pcmd)
            logging.error("stdout: %s",
                out.rstrip().replace("\n", "\n  "))
            logging.error("stderr: %s",
                err.rstrip().replace("\n", "\n  "))
        raise e


def decode_binary(binary, verbose=True):
    try:
        return binary.decode('utf-8')
    except UnicodeDecodeError as e:
        if verbose:
            logging.warning("Failed to decode blob: %s", e)
            logging.warning("blob=%s", binary.decode(errors='replace'))
        return binary.decode('utf-8', errors='replace')
