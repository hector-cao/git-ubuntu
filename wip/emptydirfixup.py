import argparse
import collections
import os
import subprocess

import pygit2


# Modeled on gitubuntu.GitUbuntuRepository._add_missing_tree_dirs
def _add_empty_dirs(repo, tree, empty_dirs, _sub_path=()):

    # tree_builder is None if we don't need one yet, or is the replacement
    # for the tree object for this recursive call
    tree_builder = None

    for child in empty_dirs[_sub_path]:
        old_subtree = tree[child] if tree and child in tree else None
        new_subtree_id = _add_empty_dirs(
            repo=repo,
            _sub_path=_sub_path + (child,),
            tree=old_subtree,
            empty_dirs=empty_dirs,
        )
        if old_subtree and old_subtree.id == new_subtree_id:
            continue

        if tree_builder is None:
            if tree is None:
                tree_builder = repo.TreeBuilder()
            else:
                tree_builder = repo.TreeBuilder(repo.get(tree.id))

        if tree_builder.get(child):
            tree_builder.remove(child)
        tree_builder.insert(                 # (takes no kwargs)
            child,                           # name
            new_subtree_id,                  # oid
            pygit2.GIT_FILEMODE_TREE,        # attr
        )

    if tree_builder is None:
        if tree and len(tree):
            return tree.id
        else:
            return repo.TreeBuilder().write()
    else:
        return tree_builder.write()


def _find_empty_dirs(repo, tree, _sub_path=()):
    if not len(tree):
        yield _sub_path
    for entry in tree:
        if entry.type == pygit2.GIT_OBJ_TREE:
            yield from _find_empty_dirs(
                repo=repo,
                tree=repo.get(entry.id),
                _sub_path=_sub_path + (entry.name,),
            )


def _expand_empty_dirs(input_dirs):
    result = collections.defaultdict(set)
    for input_dir in input_dirs:
        for i in range(len(input_dir)):
            result[input_dir[:i]].add(input_dir[i])
    return result


def fixup_commit(repo, commit, empty_dirs):
    assert len(commit.parents) == 1
    return repo.create_commit(                              # (takes no kwargs)
        None,                                               # ref
        commit.author,                                      # author
        commit.committer,                                   # committer
        commit.message,                                     # message
        _add_empty_dirs(
            repo=repo,
            tree=commit.tree,
            empty_dirs=empty_dirs,
        ),                                                  # tree
        [parent.id for parent in commit.parents],           # parents
    )


def main_fix_many(args):
    subprocess.check_call([
        'git',
        'rebase',
        '-x',
        f"python3 {__file__} fix-head",
        args.base_commit,
    ])


def main_fix_head(args):
    repo = pygit2.Repository(pygit2.discover_repository(os.getcwd()))
    old_commit = repo.head.peel(pygit2.Commit)
    assert len(old_commit.parents) == 1, "HEAD may not be a merge commit"
    flat_empty_dirs = list(
        _find_empty_dirs(repo, old_commit.parents[0].peel(pygit2.Tree)),
    )
    print(f"Old HEAD was {old_commit.id!s}")
    print("Reinstating the following empty directories:")
    printable_flat_empty_dirs = ('/'.join(path) for path in flat_empty_dirs)
    print("\n".join(f"    {path}" for path in printable_flat_empty_dirs))
    fixed_commit = fixup_commit(
        repo=repo,
        commit=old_commit,
        empty_dirs=_expand_empty_dirs(flat_empty_dirs),
    )
    repo.head.set_target(
        fixed_commit,
        f"Empty directory fixup of {old_commit.id!s}",
    )
    print(f"New HEAD is {fixed_commit!s}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(required=True)

    fix_head = subparsers.add_parser('fix-head')
    fix_head.set_defaults(func=main_fix_head)

    fix_many = subparsers.add_parser('fix-many')
    fix_many.set_defaults(func=main_fix_many)
    fix_many.add_argument('base_commit')

    args = parser.parse_args()
    args.func(args)
