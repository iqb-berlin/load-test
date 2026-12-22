#!/usr/bin/env python3
"""
Writes a Testtakers file with numbered accounts for the load test: loadtest1, loadtest2, ...
Usage: python3 scripts/generate_testtakers.py 500 BOOKLET.SAMPLE-1
"""
import argparse
from xml.etree import ElementTree

# Used for logins and groups, which must be unique across all workspaces of a Testcenter
PREFIX = 'loadtest'
# Every login starts a new test, so the accounts can be used for any number of runs
MODE = 'run-hot-restart'
# About one school class. A group monitor watches one group.
GROUP_SIZE = 30
OUTPUT_FILE = 'loadtest-testtakers.xml'


def create_testtakers(count: int, booklet: str) -> ElementTree.Element:
    root = ElementTree.Element('Testtakers', {
        'xmlns:xsi': 'http://www.w3.org/2001/XMLSchema-instance',
        'xsi:noNamespaceSchemaLocation': 'https://w3id.org/iqb/spec/testcenter-testtaker-xml/18.3'
    })
    metadata = ElementTree.SubElement(root, 'Metadata')
    ElementTree.SubElement(metadata, 'Description').text = 'Accounts for load tests'

    for first in range(1, count + 1, GROUP_SIZE):
        number = first // GROUP_SIZE + 1
        group = ElementTree.SubElement(root, 'Group', id=f'{PREFIX}-group{number}', label=f'Load test {number}')
        for user_id in range(first, min(first + GROUP_SIZE, count + 1)):
            login = ElementTree.SubElement(group, 'Login', mode=MODE, name=f'{PREFIX}{user_id}')
            ElementTree.SubElement(login, 'Booklet').text = booklet
    return root


def main():
    parser = argparse.ArgumentParser(description='Writes a Testtakers file with numbered accounts for the load test.')
    parser.add_argument('count', type=int, help='Number of accounts')
    parser.add_argument('booklet', help='Id of the booklet the accounts can start')
    args = parser.parse_args()
    if args.count < 1:
        parser.error('count must be at least 1')

    root = create_testtakers(args.count, args.booklet)
    ElementTree.indent(root)
    ElementTree.ElementTree(root).write(OUTPUT_FILE, encoding='utf-8', xml_declaration=True)
    print(f'Wrote {args.count} accounts to {OUTPUT_FILE}')


if __name__ == '__main__':
    main()
