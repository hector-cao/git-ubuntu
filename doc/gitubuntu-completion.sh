SNAP_GIT_BASH_COMPLETION="/snap/git-ubuntu/current/usr/share/bash-completions/completions/git"
if [ -f $SNAP_GIT_BASH_COMPLETION ]; then
	. $SNAP_GIT_BASH_COMPLETION
fi

_git_ubuntu ()
{
	local subcommands="
		build
		build-source
		clone
		import
		import-local
		import-ppa
		lint
		merge
		queue
		remote
		review
		submit
		tag
		"
	local all_opts="
		-h --help
		-l --pullfile
		-v --verbose
		-p --parentfile
		"
	local net_opts="
		--proto
		--retries
		--retry-backoffs
		"
	local subcommand="$(__git_find_on_cmdline "$subcommands")"
	if [ -z "$subcommand" ]; then
		__gitcomp "
			$subcommands
			$all_opts
			"
		return
	fi

	case "$subcommand,$cur" in
		build,--*)
			__gitcomp "
				--commitish
				--dl-cache
				--for-merge
				--keep-build-env
				--lxd-profile
				--lxd-image
				--no-lxd
				--no-pristine-tar
				--sign
				--
				$all_opts
				$net_opts
				"
			;;
		build-source,--*)
			__gitcomp "
				--commitish
				--dl-cache
				--for-merge
				--keep-build-env
				--lxd-profile
				--lxd-image
				--no-lxd
				--no-pristine-tar
				--sign
				--
				$all_opts
				$net_opts
				"
			;;
		clone,--*)
			__gitcomp "
				-l --lp-user
				$all_opts
				$net_opts
				"
			;;
		import,--*)
			__gitcomp "
				--active-series-only
                                --allow-applied-failures
				-d --directory
				--dl-cache
				--fixup-devel
				-o --lp-owner
				-l --lp-user
				--no-clean
				--no-fetch
				--no-push
				--reimport
				--skip-applied
				--skip-orig
				$all_opts
				$net_opts
				"
			;;
		import-local,--*)
			__gitcomp "
				-d --directory
				--skip-applied
				--skip-orig
				$all_opts
				"
			;;
		import-ppa,--*)
			__gitcomp "
				-d --directory
				--dl-cache
				-l --lp-user
				--skip-orig
				$all_opts
				$net_opts
				"
			;;
		lint,--*)
			__gitcomp "
				-d --directory
				--lint-namespace
				--target-branch
				$all_opts
				"
			;;
		merge,--*)
			__gitcomp "
				start
				finish
				--bug
				-d --directory
				-f --force
				--release
				--tag-only
				$all_opts
				"
			;;
		queue,--*)
			__gitcomp "
				clean
				sync
				-d --directory
				--new
				--no-fetch
				--no-trim
				--orphan
				--parent
				--series
				--source
				--unapproved
				$all_opts
				$net_opts
				"
			;;
		remote,--*)
			__gitcomp "
				add
				-d --directory
				-l --lp-user
				--no-fetch
				--package
				-r --remote-name
				$all_opts
				$net_opts
				"
			;;
		review,--*)
			__gitcomp "
				--add-comment
				--clone
				$all_opts
				$net_opts
				"
			;;
		tag,--*)
			__gitcomp "
				--bug
				-d --directory
				--deconstruct
				--format
				--logical
				--print-name-only
				--reconstruct
				--upload
				--force
				$all_opts
				"
			;;
	esac
}

if [ -a "`type -t __git_find_on_cmdline`" ]; then
	alias __git_find_on_cmdline=__git_find_subcommand
fi
