git-ubuntu
==========

.. A single sentence that says what the product is, succinctly and memorably

git-ubuntu is tooling that provides unified git-based workflows for the
development of Ubuntu source packages.

.. A paragraph of one to three short sentences, that describe what the product
   does.

The git-ubuntu importer service maintains a view of the entire packaging
version history of Ubuntu source packages using git repositories with a common
branching and tagging scheme. The git-ubuntu CLI provides tooling and
automation that understands these repositories to make the development of
Ubuntu itself easier.

.. A third paragraph of similar length, this time explaining what need the
   product meets.

Since Ubuntu's packaging architecture pre-dates git, different packages have
evolved to use different mechanisms to achieve the same thing. Developers had
to learn them all in order to be effective when working across a wide range of
packages. git-ubuntu's unification of these mechanisms allows for simpler, more
general tooling, which results in faster onboarding of new developers and
easier "drive-by" contributions.

.. Finally, a paragraph that describes whom the product is useful for.

git-ubuntu is useful for those inspecting, working on, or looking to contribute
to Ubuntu source packages themselves.

.. toctree::
    :maxdepth: 2
    :caption: Contents:

    explanation/index
    howto
