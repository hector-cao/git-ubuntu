import collections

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


def _fixup_empty_dirs(repo, source_tree, target_tree):
    return _add_empty_dirs(
        repo=repo,
        tree=target_tree,
        empty_dirs=_expand_empty_dirs(_find_empty_dirs(repo, source_tree)),
    )


def fixup_commit(repo, commit):
    assert len(commit.parents) == 1
    return repo.create_commit(                              # (takes no kwargs)
        None,                                               # ref
        commit.author,                                      # author
        commit.committer,                                   # committer
        commit.message,                                     # message
        _fixup_empty_dirs(
            repo=repo,
            source_tree=commit.parents[0].peel(pygit2.Tree),
            target_tree=commit.tree,
        ),                                                  # tree
        [parent.id for parent in commit.parents],           # parents
    )
