_git_ubuntu ()
{
	local subcommands="
		import build build-source merge clone tag queue
		import-local import-ppa remote
		"
	local all_opts="
		--verbose --parentfile= --pullfile= --help
		"
	local net_opts="
		--retries --retry-backoffs --proto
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
		import,--*)
			__gitcomp "
				--active-series-only --lp-user
				--directory --no-clean --dl-cache
				--no-fetch --no-push --lp-owner
				$all_opts $net_opts
				"
			;;
		build,--*)
			__gitcomp "
				--dl-cache --for-merge
				$all_opts $net_opts
				"
			;;
		build-source,--*)
			__gitcomp "
				--dl-cache --for-merge --sign
				$all_opts $net_opts
				"
			;;
		merge,--*)
			__gitcomp "
				start finish --bug --force --directory
				--tag-only --release
				$all_opts
				"
			;;
		clone,--*)
			__gitcomp "
				--lp-user
				$all_opts $net_opts
				"
			;;
		tag,--*)
			__gitcomp "
				--bug --format --logical --upload
				--deconstruct --force --reconstruct
				$all_opts
				"
			;;
		queue,--*)
			__gitcomp "
				sync
				$all_opts $net_opts
				"
			;;
		import-local,--*)
			__gitcomp "
				--patches-applied
				$all_opts
				"
			;;
		import-ppa,--*)
			__gitcomp "
				--directory --lp-owner --no-fetch
				--dl-cache --lp-user --no-push
				--no-clean
				$all_opts $net_opts
				"
			;;
		remote,--*)
			__gitcomp "
				add --no-fetch --lp-user
				$all_opts $net_opts
				"
			;;
	esac
}

if [ -a "`type -t __git_find_on_cmdline`" ]; then
	alias __git_find_on_cmdline=__git_find_subcommand
fi
