import unittest.mock
import pytest

import gitubuntu.importer_service
import gitubuntu.importer_service_poller as target


@pytest.mark.parametrize(['input_dict', 'expected_output'], [
    ({}, False),
    ({'pkgnames_to_import': {'pkg'}}, True),
    ({'whitelist': {'pkg'}}, True),
    ({'pkgnames_to_import': {'pkg'}, 'blacklist': {'pkg'}}, False),
])
def test_create_filter_func(input_dict, expected_output):
    """create_filter_func() returns a function that behaves as expected

    (When not using whitelist_team; that case is tested below)

    :param dict input_dict: input parameters to create_filter_func() (except
        the lp parameter that will be added).
    :param bool expected_output: the expected output when the created
        filter_func is called with a single parameter 'pkg'.
    """
    filter_func = target.create_filter_func(lp=None, **input_dict)
    assert filter_func('pkg') is expected_output


@pytest.mark.parametrize(['input_dict', 'has_import_repository_result', 'expected_output'], [
    ({'whitelist_team': 'team'}, False, False),
    ({'whitelist_team': 'team'}, True, True),
])
@unittest.mock.patch('gitubuntu.importer_service.has_import_repository')
def test_create_filter_func_whitelist_team(
    has_import_repository,
    input_dict,
    has_import_repository_result,
    expected_output,
):
    """create_filter_func() returns a function that behaves as expected

    (When using whitelist_team; the other cases are tested above)

    :param unittest.mock.Mock has_import_repository: the patched
        has_import_repository mock.
    :param dict input_dict: input parameters to create_filter_func() (except
        the lp parameter that will be added).
    :param bool has_import_repository_result: the return value of
        has_import_repository to fake.
    :param bool expected_output: the expected output when the created
        filter_func is called with a single parameter 'pkg'.
    """
    has_import_repository.return_value = has_import_repository_result
    filter_func = target.create_filter_func(
        lp=unittest.mock.sentinel.lp,
        **input_dict,
    )
    result = filter_func('pkg')
    has_import_repository.assert_called_once_with(
        lp=unittest.mock.sentinel.lp,
        team='team',
        package='pkg',
    )
    assert result is expected_output
