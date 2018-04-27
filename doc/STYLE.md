 * Standard exception rules apply: if there's a reason to break the rule that
   applies to a specific case but not generally, break the rule. If it applies
   generally, change the policy first.

 * Follow PEP8.

 * Single quotes for strings, with one exception: double quotes for English
   prose or phrases, such as string that might be translatable, to avoid
   collisions with apostrophes (when writing as well as for the future).

 * If a line is too long, break it immediately after a (, and indent the next
   line by one extra indent only (not hanging).

 * If a method call goes to multiple lines, use one parameter per line, each
   ending in a trailing comma including the last parameter, and the closing
   bracket on a separate final line.

 * If more than a few parameters, use the keyword argument form in method calls
   so that the reader doesn't have to depend on argument ordering to understand
   the code.

 * Avoid wrapping for, if, while and similar statements across multiple lines;
   make them shorter instead (eg. by calculating things and storing the results
   in variables first, and then using those).

 * Where appropriate, consider making constants scoped within a method or
   function a keyword parameter with a default instead.

 * Subcommand modules must be leaves. No cycles in the import graphs.

 * In snapcraft.yaml, cache external dependencies on our infrastructure
   wherever possible.
