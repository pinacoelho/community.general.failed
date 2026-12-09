#!/usr/bin/python
# -*- coding: utf-8 -*-

# Copyright: (c) 2012, Jan-Piet Mens <jpmens () gmail.com>
# Copyright: (c) 2015, Ales Nosek <anosek.nosek () gmail.com>
# Copyright: (c) 2017, Ansible Project
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)

from __future__ import absolute_import, division, print_function
from ansible.module_utils.common.text.converters import to_bytes, to_text
from ansible.module_utils.basic import AnsibleModule
import traceback
import tempfile
import re
import os
import io
import inspect
__metaclass__ = type


DOCUMENTATION = r'''
---
module: stanza_file_2
short_description: Tweak settings in stanza files
extends_documentation_fragment: files
description:
     - Manage (add, remove, change) individual settings in a stanza-style file without having
       to manage the file as a whole with, say, M(ansible.builtin.template) or M(ansible.builtin.assemble).
     - Adds missing stanzas if they don't exist.
     - This module adds missing ending newlines to files to keep in line with the POSIX standard, even when
       no other modifications need to be applied.
options:
  path:
    description:
      - Path to the stanza-style file; this file is created if required.
    type: path
    required: true
  stanza:
    description:
      - Stanza name in stanza file. This is added if C(state=present) automatically when
        a single value is being set.
      - If left empty or set to C(null), the I(option) will be placed before the first I(stanza).
      - Using C(null) is also required if the config format does not support stanzas.
    type: str
    required: true
  option:
    description:
      - If set (required for changing a I(value)), this is the name of the option.
      - May be omitted if adding/removing a whole I(stanza).
    type: str
  value:
    description:
      - The string value to be associated with an I(option).
      - May be omitted when removing an I(option).
      - Mutually exclusive with I(values).
      - I(value=v) is equivalent to I(values=[v]).
    type: str
  values:
    description:
      - The string value to be associated with an I(option).
      - May be omitted when removing an I(option).
      - Mutually exclusive with I(value).
      - I(value=v) is equivalent to I(values=[v]).
    type: list
    elements: str
    version_added: 3.6.0
  backup:
    description:
      - Create a backup file including the timestamp information so you can get
        the original file back if you somehow clobbered it incorrectly.
    type: bool
    default: no
  state:
    description:
      - If set to C(absent) and I(exclusive) set to C(yes) all matching I(option) lines are removed.
      - If set to C(absent) and I(exclusive) set to C(no) the specified C(option=value) lines are removed,
        but the other I(option)s with the same name are not touched.
      - If set to C(present) and I(exclusive) set to C(no) the specified C(option=values) lines are added,
        but the other I(option)s with the same name are not touched.
      - If set to C(present) and I(exclusive) set to C(yes) all given C(option=values) lines will be
        added and the other I(option)s with the same name are removed.
    type: str
    choices: [ absent, present ]
    default: present
  exclusive:
    description:
      - If set to C(yes) (default), all matching I(option) lines are removed when I(state=absent),
        or replaced when I(state=present).
      - If set to C(no), only the specified I(value(s)) are added when I(state=present),
        or removed when I(state=absent), and existing ones are not modified.
    type: bool
    default: yes
    version_added: 3.6.0
  no_extra_spaces:
    description:
      - Do not insert spaces before and after '=' symbol.
    type: bool
    default: no
  create:
    description:
      - If set to C(no), the module will fail if the file does not already exist.
      - By default it will create the file if it is missing.
    type: bool
    default: yes
  allow_no_value:
    description:
      - Allow option without value and without '=' symbol.
    type: bool
    default: no
notes:
   - While it is possible to add an I(option) without specifying a I(value), this makes no sense.
   - As of Ansible 2.3, the I(dest) option has been changed to I(path) as default, but I(dest) still works as well.
   - As of community.general 3.2.0, UTF-8 BOM markers are discarded when reading files.
author:
    - Jan-Piet Mens (@jpmens)
    - Ales Nosek (@noseka1)
'''

EXAMPLES = r'''

- name: Ensure "fav=lemonade is in stanza "drinks:" in specified file
  community.general.stanza_file:
    path: /etc/conf
    stanza: drinks
    option: fav
    value: lemonade
    mode: '0600'
    backup: yes

- name: Ensure "temperature=cold is in stanza "drinks:" in specified file
  community.general.stanza_file:
    path: /etc/anotherconf
    stanza: drinks
    option: temperature
    value: cold
    backup: yes

- name: Add "beverage=lemon juice" is in stanza "drinks:" in specified file
  community.general.stanza_file:
    path: /etc/conf
    stanza: drinks
    option: beverage
    value: lemon juice
    mode: '0600'
    state: present
    exclusive: no

- name: Ensure multiple values "beverage=coke" and "beverage=pepsi" are in stanza "drinks:" in specified file
  community.general.stanza_file:
    path: /etc/conf
    stanza: drinks
    option: beverage
    values:
      - coke
      - pepsi
    mode: '0600'
    state: present
'''


stanza_pattern = '^[A-Za-z0-9_]+:'

##############################################################################


def match_option(option, line):
    option = re.escape(option)
    return re.match('[#;]?( |\t)*(%s)( |\t)*(=|$)( |\t)*(.*)' % option, line)


##############################################################################
def match_active_option(option, line):
    option = re.escape(option)
    return re.match('( |\t)*(%s)( |\t)*(=|$)( |\t)*(.*)' % option, line)


##############################################################################
def update_stanza_line(changed, stanza_lines, index, changed_lines, newline, msg):
    option_changed = stanza_lines[index] != newline
    changed = changed or option_changed
    if option_changed:
        msg = 'option changed'
    stanza_lines[index] = newline
    changed_lines[index] = 1
    return (changed, msg)


##############################################################################
# deduplicate entries in values
def dedup(values):
    values_unique = []
    [values_unique.append(to_text(
        value)) for value in values if value not in values_unique and value is not None]
    values = values_unique
    return values_unique


##############################################################################
# Find the first, and after-last line of a stanza.  The 'None'-stanza is at the
# head of the file, and ends at EOF, or the first named stanza.
def find_stanza(stanza, lines):

    start = 0

    # Find start and end of stanza
    if not stanza or stanza is None:
        # If no stanza is defined, consider stanza starts at line 0
        # Scan until a "stanza:" is found
        for index, line in enumerate(lines):
            if re.match(stanza_pattern, line):
                return (True, 0, index)
        # If we reach the EOF, there's no stanza, the whole file is a "None" stanza
        return (True, 0, len(lines))

    found = False
    for index, line in enumerate(lines):
        # find start and end of stanza
        if line.startswith(u'%s:' % stanza):
            # Found the named stanza.  Mark start line, and flag as "inside"
            start = index
            found = True
        elif found and re.match(stanza_pattern, line):
            # Found another "stanza:" while "inside".
            # Mark and exit.
            return (True, start, index)

    # Doesn't contain the named stanza, point past end.
    if not found:
        return (False, len(lines), len(lines))

    # If we didn't escape on any of the previous returns, we found the start and went all the way to the end of file.
    return (found, start, len(lines))


##############################################################################
def get_file(module, filename, create):

    if not os.path.exists(filename):
        if not create:
            module.fail_json(
                rc=257, msg='Destination %s does not exist!' % filename)
        destpath = os.path.dirname(filename)
        if not os.path.exists(destpath) and not module.check_mode:
            os.makedirs(destpath)
        file_lines = []
    else:
        with io.open(filename, 'r', encoding="utf-8-sig") as stanza_file:
            file_lines = [to_text(line) for line in stanza_file.readlines()]

    return file_lines


##############################################################################
def clean_lines(changed, lines):
    # stanza file could be empty
    if not lines:
        lines = []
        lines.append(u'\n')
        changed = True
    # last line of file may be missing a trailing newline - fixing it
    if lines[-1] == u'' or lines[-1][-1] != u'\n':
        lines[-1] += u'\n'
        changed = True

    return (changed, lines)


##############################################################################
def do_stanza(module, filename, stanza=None, option=None, values=None,
              state='present', exclusive=True, backup=False, no_extra_spaces=False,
              create=True, allow_no_value=False):

    if stanza is not None:
        stanza = to_text(stanza)

    if option is not None:
        option = to_text(option)

    # deduplicate entries in values
    values = dedup(values)

    diff = dict(
        before='',
        after='',
        before_header='%s (content)' % filename,
        after_header='%s (content)' % filename,
    )

    file_lines = get_file(module, filename, create)

    if module._diff:
        diff['before'] = u''.join(file_lines)

    changed = False

    (changed, file_lines) = clean_lines(file_lines, changed)

    msg = 'OK'

    if no_extra_spaces:
        assignment_format = u'%s=%s\n'
    else:
        assignment_format = u'%s = %s\n'

    if not stanza or stanza is None:
        pad = u''
    else:
        pad = u'  '

    option_no_value_present = False

    non_blank_non_comment_pattern = re.compile(to_text(r'^[ \t]*([#;].*)?$'))

    before = after = []
    stanza_lines = []

    # Find the stanza.
    # For "None"   return True, 0, first-non-None line (can be 0 if file starts with "Stanza:")
    # For "Stanza" return True, "Stanza:" line, next "Stanza:" line (or len)
    # - OR -       return False, len, len
    (found_stanza, stanza_start, stanza_end) = find_stanza(stanza, file_lines)

    # Split file into three sections
    before = file_lines[0:stanza_start]
    stanza_lines = file_lines[stanza_start:stanza_end]
    after = file_lines[stanza_end:len(file_lines)]

    # Keep track of changed stanza_lines
    changed_lines = [0] * len(stanza_lines)

    # handling multiple instances of option=value when state is 'present' with/without exclusive is a bit complex
    #
    # 1. edit all lines where we have a option=value pair with a matching value in values[]
    # 2. edit all the remaing lines where we have a matching option
    # 3. delete remaining lines where we have a matching option
    # 4. insert missing option line(s) at the end of the stanza

    if state == 'present' and len(stanza_lines) == 0:
        if stanza is None:
            stanza_lines.insert(0, u'\n')
        else:
            stanza_lines.insert(0, u'%s:\n' % stanza)
        changed_lines.insert(0, 0)

    if state == 'present' and option:
        found = False

        for index, line in enumerate(stanza_lines):
            match = match_option(option, line)
            if match:
                if values and match.group(6) in values:
                    matched_value = match.group(6)
                    if not matched_value and allow_no_value:
                        # replace existing option with no value line(s)
                        newline = pad + u'%s\n' % option
                        option_no_value_present = True
                    else:
                        # replace existing option=value line(s)
                        newline = pad + \
                            assignment_format % (option, matched_value)
                    (changed, msg) = update_stanza_line(
                        changed, stanza_lines, index, changed_lines, newline, msg)
                    values.remove(matched_value)
                elif not values and allow_no_value:
                    # replace existing option with no value line(s)
                    newline = pad + u'%s\n' % option
                    (changed, msg) = update_stanza_line(
                        changed, stanza_lines, index, changed_lines, newline, msg)
                    option_no_value_present = True
                    break

    if state == 'present' and exclusive and not allow_no_value:
        # override option with no value to option with value if not allow_no_value
        if len(values) > 0:
            for index, line in enumerate(stanza_lines):
                if not changed_lines[index] and match_active_option(option, stanza_lines[index]):
                    newline = pad + assignment_format % (option, values.pop(0))
                    (changed, msg) = update_stanza_line(
                        changed, stanza_lines, index, changed_lines, newline, msg)
                    if len(values) == 0:
                        break
        # remove all remaining option occurrences from the rest of the stanza
        for index in range(len(stanza_lines) - 1, 0, -1):
            if not changed_lines[index] and match_active_option(option, stanza_lines[index]):
                del stanza_lines[index]
                del changed_lines[index]
                changed = True
                msg = 'option changed'

    if state == 'present':
        # insert missing option line(s) at the end of the stanza
        for index in range(len(stanza_lines), 0, -1):
            # search backwards for previous non-blank or non-comment line
            if not non_blank_non_comment_pattern.match(stanza_lines[index - 1]):
                if option and values:
                    # insert option line(s)
                    for element in values[::-1]:
                        # items are added backwards, so traverse the list backwards to not confuse the user
                        # otherwise some of their options might appear in reverse order for whatever fancy reason ¯\_(ツ)_/¯
                        if element is not None:
                            # insert option=value line
                            stanza_lines.insert(
                                index, pad + assignment_format % (option, element))
                            msg = 'option added'
                            changed = True
                        elif element is None and allow_no_value:
                            # insert option with no value line
                            stanza_lines.insert(index, pad + u'%s\n' % option)
                            msg = 'option added'
                            changed = True
                elif option and not values and allow_no_value and not option_no_value_present:
                    # insert option with no value line(s)
                    stanza_lines.insert(index, pad + u'%s\n' % option)
                    msg = 'option added'
                    changed = True
                break

    if state == 'absent':
        if option:
            if exclusive:
                # delete all option line(s) with given option and ignore value
                new_stanza_lines = [line for line in stanza_lines if not (
                    match_active_option(option, line))]
                if stanza_lines != new_stanza_lines:
                    changed = True
                    msg = 'option changed'
                    stanza_lines = new_stanza_lines
            elif not exclusive and len(values) > 0:
                # delete specified option=value line(s)
                new_stanza_lines = [i for i in stanza_lines if not (match_active_option(
                    option, i) and match_active_option(option, i).group(6) in values)]
                if stanza_lines != new_stanza_lines:
                    changed = True
                    msg = 'option changed'
                    stanza_lines = new_stanza_lines
        else:
            # drop the entire stanza
            if stanza_lines:
                stanza_lines = []
                msg = 'stanza removed'
                changed = True

    # Adding a non-existing stanza
    if not found_stanza and state == 'present':
        if len(stanza_lines) > 0 and stanza_lines[-1] != u'\n':
            file_lines.append(u'\n')
            file_lines.append(u'%s:\n' % stanza)
            msg = 'stanza and option added'
        if option and values:
            for value in values:
                file_lines.append(pad + assignment_format % (option, value))
        elif option and not values and allow_no_value:
            file_lines.append(pad + u'%s\n' % option)
        else:
            msg = 'only stanza added'
        changed = True

    # Add a new-line between sections if needed
    if len(before) > 0 and len(stanza_lines) > 0 and not (before[-1] == u'\n' and stanza_lines[0] == u'\n'):
        before.append(u'\n')
    if len(stanza_lines) > 0 and len(after) > 0 and not (stanza_lines[-1] == u'\n' and after[0] == u'\n'):
        stanza_lines.append(u'\n')
    # reassemble the file_lines after manipulation
    file_lines = before + stanza_lines + after

    # JPC Trim empty lines at BOF
    while len(file_lines) > 1 and file_lines[0] == u'\n':
        del file_lines[0]
    # JPC Trim empty lines at EOF.
    while len(file_lines) > 1 and file_lines[-1]:
        del file_lines[-1:]
    # JPC Trim duplicate empty lines
    for i in range(len(file_lines), 0, -1):
        if file_lines[i] == u'\n' and file_lines[i-1] == u'\n':
            del file_lines[i]

    if module._diff:
        diff['after'] = u''.join(file_lines)

    backup_file = None
    if changed and not module.check_mode:
        if backup:
            backup_file = module.backup_local(filename)

        encoded_file_lines = [to_bytes(line) for line in file_lines]
        try:
            tmpfd, tmpfile = tempfile.mkstemp(dir=module.tmpdir)
            f = os.fdopen(tmpfd, 'wb')
            f.writelines(encoded_file_lines)
            f.close()
        except IOError:
            module.fail_json(msg="Unable to create temporary file %s",
                             traceback=traceback.format_exc())

        try:
            module.atomic_move(tmpfile, filename)
        except IOError:
            module.ansible.fail_json(msg='Unable to move temporary \
                                   file %s to %s, IOError' % (tmpfile, filename), traceback=traceback.format_exc())

    return (changed, backup_file, diff, msg)


##############################################################################
def main():

    module = AnsibleModule(
        argument_spec=dict(
            path=dict(type='path', required=True),
            stanza=dict(type='str', required=True),
            option=dict(type='str'),
            value=dict(type='str'),
            values=dict(type='list', elements='str'),
            backup=dict(type='bool', default=False),
            state=dict(type='str', default='present',
                       choices=['absent', 'present']),
            exclusive=dict(type='bool', default=True),
            no_extra_spaces=dict(type='bool', default=False),
            allow_no_value=dict(type='bool', default=False),
            create=dict(type='bool', default=True)
        ),
        mutually_exclusive=[
            ['value', 'values']
        ],
        add_file_common_args=True,
        supports_check_mode=True,
    )

    path = module.params['path']
    stanza = module.params['stanza']
    option = module.params['option']
    value = module.params['value']
    values = module.params['values']
    state = module.params['state']
    exclusive = module.params['exclusive']
    backup = module.params['backup']
    no_extra_spaces = module.params['no_extra_spaces']
    allow_no_value = module.params['allow_no_value']
    create = module.params['create']

    if state == 'present' and not allow_no_value and value is None and not values:
        module.fail_json(
            msg="Parameter 'value(s)' must be defined if state=present and allow_no_value=False.")

    if value is not None:
        values = [value]
    elif values is None:
        values = []

    (changed, backup_file, diff, msg) = do_stanza(module, path, stanza, option,
                                                  values, state, exclusive, backup, no_extra_spaces, create, allow_no_value)

    if not module.check_mode and os.path.exists(path):
        file_args = module.load_file_common_arguments(module.params)
        changed = module.set_fs_attributes_if_different(file_args, changed)

    results = dict(
        changed=changed,
        diff=diff,
        msg=msg,
        path=path,
    )
    if backup_file is not None:
        results['backup_file'] = backup_file

    # Mission complete
    module.exit_json(**results)


##############################################################################

if __name__ == '__main__':
    main()
