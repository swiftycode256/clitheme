# Copyright © 2023-2026 swiftycode

# This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.
# You should have received a copy of the GNU General Public License along with this program. If not, see <https://www.gnu.org/licenses/>.

import re
import math
import copy
from typing import Optional, Union, List, Dict, Tuple, Literal

from ._sections import entry_block
from .. import _globalvar, _version
from . import _data_handlers

class GeneratorObject(_data_handlers.DataHandlers):

    OptionsDict=Dict[str, Union[int,bool]]
    ## Defined option groups
    lead_indent_options=["leadtabindents", "leadspaces"]
    content_subst_options=["substvar", "linebounds"]
    char_subst_options=["substesc", "substchar"]
    subst_options=content_subst_options+char_subst_options
    command_filter_options=["strictcmdmatch", "exactcmdmatch", "smartcmdmatch", "normalcmdmatch"]+["foregroundonly"]
    substrules_options=["subststdoutonly", "subststderronly", "substallstreams"] \
                      +["endmatchhere", "foregroundonly", "nlmatchcurpos"]
    
    # options used in handle_block_input
    block_input_options=lead_indent_options+subst_options

    # value options: options requiring an integer value
    value_options=lead_indent_options
    # on/off options (use no<...> to disable)
    bool_options=subst_options+substrules_options[3:]
    # only one of these options can be set to true at the same time (specific to groups)
    switch_options=[command_filter_options[:4]]
    # Disable these options for now (BETA)
    # switch_options+=[substrules_options[:3]]
    substvar_banphrases=['{', '}', '[', ']', '(', ')']

    def __init__(self, file_content: str, custom_infofile_name: str, filename: str, path: str, close_db: bool):
        # data to keep track of
        self.warnings: Dict[str, bool]={}
        self.parsed_lines=set() # For parse_content functions
        self.parsed_option_lines=set() # For parse_options functions
        self.section_parsing=False
        self.parsed_sections=[]
        self.lines_data=file_content.splitlines()
        self.lineindex=-1 # counter extra +1 operation at beginning
        self.global_options={}
        self.really_really_global_options={} # options defined outside any sections
        self.global_variables={}
        self.really_really_global_variables={} # variables defined outside any sections
        # For in_domainapp and in_subsection in {entries}
        self.in_domainapp=""
        self.in_subsection=""
        # Line numbers of the lines returned by the last handle_block_input_splitlines call
        self.last_block_line_numbers: List[int]=[]

        self.custom_infofile_name=custom_infofile_name
        self.filename=filename
        self.file_content=file_content
        self.file_id=_globalvar.gen_uuid()
        _data_handlers.DataHandlers.__init__(self, path)
        # Whether to close database after finishing (used by test programs)
        self.close_db=close_db
    def is_ignore_line(self) -> bool:
        return self.get_current_line().strip()=="" or self.get_current_line().strip().startswith('#')
    def goto_next_line(self) -> bool:
        while self.lineindex<len(self.lines_data)-1:
            self.lineindex+=1
            # stop at non-empty or non-comment line
            if not self.is_ignore_line(): return True
        else: return False # End of file
    def linenum(self) -> int:
        return self.lineindex+1
    def get_current_line(self) -> str:
        return self.lines_data[self.lineindex]
    def handle_invalid_phrase(self, name: str):
        self.handle_syntax_error(self.fd.feof("invalid-phrase-err", "Line {num}: Unexpected \"{phrase}\"", phrase=self.fmt(name), num=self.linenum()))
    def handle_unterminated_section(self, name: str):
        self.handle_error(self.fd.feof("unterminated-section-err", "Unterminated {name} section at end of file", name=name))
    def check_enough_args(self, phrases: List[str], count: int, disp: Optional[str]=None, check_processed: bool=True):
        if check_processed:
            # Check processed phrases after the first
            processed=self.parse_content(' '.join(phrases[1:]), pure_name=True, ignore_options=True)
            # If rest of content only contains spaces
            success=len(processed.split())+1>=count
        else:
            # Check unprocessed phrases
            success=len(phrases)>=count

        if not success:
            if disp==None: disp=phrases[0]
            self.handle_syntax_error(self.fd.feof("not-enough-args-err", "Line {num}: Not enough arguments for \"{phrase}\"", phrase=self.fmt(disp), num=self.linenum()))
        
    def check_extra_args(self, phrases: List[str], count: int, disp: Optional[str]=None, check_processed: bool=True):
        if check_processed:
            # Check processed phrases after the first
            processed=self.parse_content(' '.join(phrases[1:]), pure_name=True, ignore_options=True)
            # If rest of content only contains spaces
            success=len(processed.split())+1<=count
        else:
            # Check unprocessed phrases
            success=len(phrases)<=count

        if not success:
            if disp==None: disp=phrases[0]
            self.handle_syntax_error(self.fd.feof("extra-arguments-err", "Line {num}: Extra arguments after \"{phrase}\"", num=self.linenum(), phrase=self.fmt(disp)))
    def check_version(self, version_str: str):
        match_result=re.match(rf"^(?P<major>\d+)\.(?P<minor>\d+)(-beta(?P<beta>\d+))?$", version_str)
        if match_result==None or int(match_result.group('major'))<2:
            self.handle_syntax_error(self.fd.feof("invalid-version-err", "Line {num}: Invalid version information \"{ver}\"", ver=self.fmt(version_str), num=self.linenum()))
        else:
            major=int(match_result.group('major'))
            minor=int(match_result.group('minor'))
            version_ok= _version.major>major \
                or (_version.major==major and _version.minor>minor)
            # Process next if major and minor are equal
            eq_cond=_version.major==major and _version.minor==minor
            if match_result.group('beta')!=None:
                if _version.beta_release!=None:
                    version_ok=version_ok \
                        or (eq_cond and int(match_result.group('beta'))<=_version.beta_release)
                else: version_ok=version_ok or eq_cond
            else:
                # Same as _version.minor>=minor
                version_ok=version_ok or eq_cond
                # If did not specify beta, current version cannot be beta or dev
                version_ok=version_ok \
                    and _version.beta_release==None and not _version.release<0
            if not version_ok:
                self.handle_syntax_error(self.fd.feof("unsupported-version-err", "Current version of CLItheme ({cur_ver}) does not support this file (requires {req_ver} or higher)", 
                        cur_ver=_globalvar.clitheme_version+ \
                            # For "dev" versions: output corresponding beta milestone
                            (f" [beta{_version.beta_release}]" if _version.beta_release!=None and not "beta" in _globalvar.clitheme_version else ""),
                        req_ver=self.fmt(version_str)), no_prefix=True)
    def parse_options(self, options_data: List[str], merge_global_options: int, allowed_options: Optional[List[str]]=None, ban_options: Optional[List[str]]=None) -> Dict[str, Union[int,bool]]:
        # merge_global_options: 0 - Don't merge; 1 - Merge self.global_options; 2 - Merge self.really_really_global_options
        # When allowed_options and ban_options specified at same time, ban_options overrides allowed_options

        # Only show error messages once per line
        h=hash((self.linenum(),tuple(options_data)))
        if h in self.parsed_option_lines:
            show_warnings=False
        else:
            show_warnings=True
            self.parsed_option_lines.add(h)
        def handle_error(msg: str):
            if show_warnings: self.handle_error(msg)
        final_options={}
        if merge_global_options!=0: final_options=copy.copy(self.global_options if merge_global_options==1 else self.really_really_global_options)
        if len(options_data)==0: return final_options # return either empty data or pre-existing global options
        options_data=self.parse_content(' '.join(options_data), pure_name=2).split()
        for x in range(len(options_data)):
            each_option=options_data[x]
            option_name_preserve_no=re.sub(r"^(?P<name>.+?)(:.+)?$", r"\g<name>", each_option)
            option_name=option_name_preserve_no
            # Only strip the "no" prefix for on/off options (e.g. don't turn "normalcmdmatch" into "rmalcmdmatch")
            if option_name.startswith("no") and option_name[2:] in self.bool_options:
                option_name=option_name[2:]
            if option_name_preserve_no in self.value_options: # must not begin with "no"
                # get value
                results=re.search(r"^(?P<name>.+?):(?P<value>.+)$", each_option)
                value: int
                if results==None: # no value specified
                    handle_error(self.fd.feof("option-without-value-err", "Line {num}: No value specified for option \"{phrase}\"", num=self.linenum(), phrase=self.fmt(option_name)))
                else: 
                    try: value=int(results.groupdict()['value'])
                    except ValueError: handle_error(self.fd.feof("option-value-not-int-err", "Line {num}: The value specified for option \"{phrase}\" is not an integer", num=self.linenum(), phrase=self.fmt(option_name)))
                    else:
                        # set option
                        final_options[option_name]=value
            elif option_name in self.bool_options:
                # if starts with no, set to false; else, set to true
                final_options[option_name]=not option_name_preserve_no.startswith("no")
            else:
                for option_group in self.switch_options:
                    if option_name_preserve_no in option_group:
                        for opt in options_data[:x]: # Check previous options only
                            if opt!=option_name_preserve_no and opt in option_group:
                                handle_error(self.fd.feof("option-conflict-err", "Line {num}: The option \"{option1}\" can't be set at the same time with \"{option2}\"", num=self.linenum(), option1=self.fmt(option_name_preserve_no), option2=self.fmt(opt)))
                        # set all other options to false
                        for opt in option_group: final_options[opt]=False
                        # set the option
                        final_options[option_name_preserve_no]=True
                        break
                else: # executed when no break occurs
                    handle_error(self.fd.feof("unknown-option-err", "Line {num}: Unknown option \"{phrase}\"", num=self.linenum(), phrase=self.fmt(option_name_preserve_no)))
                    continue
            if (allowed_options!=None and option_name not in allowed_options) or\
               (ban_options!=None and option_name in ban_options):
                handle_error(self.fd.feof("option-not-allowed-err", "Line {num}: Option \"{phrase}\" not allowed here", num=self.linenum(), phrase=self.fmt(option_name)))
        return final_options 
    def handle_set_global_options(self, options_data: List[str], really_really_global: bool=False):
        # set options globally
        if really_really_global: 
            self.really_really_global_options=self.parse_options(options_data, merge_global_options=2)
        self.global_options=self.parse_options(options_data, merge_global_options=1) 
        specified_options=self.parse_options(options_data, merge_global_options=False)
        # if manually disabled, show substvar warning again next time
        for option in self.subst_options:
            if self.global_options.get(option)!=True \
                and option in specified_options:
                self.warnings[option]=True
    def handle_setup_global_options(self):
        prev_options=copy.copy(self.global_options)
        # reset global_options to contents of really_really_global_options
        self.global_options=copy.copy(self.really_really_global_options)
        # if manually disabled, show warnings again next time
        for option in self.subst_options:
            if self.global_options.get(option)!=True and prev_options.get(option)==True:
                self.warnings[option]=True
        self.global_variables=copy.copy(self.really_really_global_variables)
    def handle_subst(self, content: str, line_number_debug: Optional[str]=None, silence_warnings: Union[bool, Tuple[bool, bool, bool]]=False, subst_var: Optional[bool]=None, subst_esc: Optional[bool]=None, subst_chars: Optional[bool]=None) -> str:
        # silence_warnings: (substvar, substesc, substchar)
        substvar_pattern=r"{{([^\s]+?)??}}"
        substchar_pattern=r"{{\[([^\s]+?)??\]}}"

        subst_var=self.global_options.get("substvar")==True if subst_var==None else subst_var
        subst_chars=self.global_options.get("substchar")==True if subst_chars==None else subst_chars
        subst_esc=self.global_options.get("substesc")==True if subst_esc==None else subst_esc

        if type(silence_warnings)==bool: silence_warn=(silence_warnings,)*3
        else: silence_warn=silence_warnings
        # Handle substvar warning
        if not silence_warn[0] and subst_var!=True and self.warnings.get('substvar')!=False:
            for match in re.finditer(substvar_pattern, content):
                if self.global_variables.get(match.group(1))!=None:
                    self.handle_warning(self.fd.feof("set-substvar-warn", "Line {num}: Attempted to reference a defined variable, but \"substvar\" option is not enabled", num=line_number_debug if line_number_debug!=None else self.linenum()))
                    # self.warnings['substvar']=False
                    break
        # get all variables used in content
        new_content=content
        if subst_var:
            offset=0
            encountered_variables=set()
            for match in re.finditer(substvar_pattern, content):
                var_name=match.group(1)
                if var_name==None or var_name.strip()=='': continue
                if var_name=="ESC": continue # skip {{ESC}}; leave it for substesc
                if re.match(r"^\[.+\]$", var_name)!=None: continue # skip substchar format

                var_content=None
                try: 
                    var_content=self.global_variables[var_name]
                except KeyError: 
                    if not silence_warn[0] and var_name not in encountered_variables: self.handle_warning(self.fd.feof("unknown-variable-warn", "Line {num}: Unknown variable \"{name}\", not performing substitution", \
                        num=line_number_debug if line_number_debug!=None else self.linenum(), name=self.fmt(var_name)))
                if var_content!=None:
                    new_content=new_content[:match.start()+offset]+var_content+new_content[match.end()+offset:]
                    offset+=len(var_content)-(match.end()-match.start())
                encountered_variables.add(var_name) # Prevent repeated warnings
        # Handle substesc warning
        if not silence_warn[1] and subst_esc!=True and self.warnings.get('substesc')!=False:
            if "{{ESC}}" in new_content:
                self.handle_warning(self.fd.feof("set-substesc-warn", "Line {num}: Attempted to use \"{{{{ESC}}}}\", but \"substesc\" option is not enabled", num=line_number_debug if line_number_debug!=None else self.linenum()))
                # self.warnings['substesc']=False
        # substesc
        if subst_esc:
            new_content=new_content.replace("{{ESC}}", "\x1b")
        # Handle substchar warning
        if not silence_warn[2] and subst_chars!=True and self.warnings.get('substchar')!=False:
            if re.search(substchar_pattern, new_content)!=None:
                self.handle_warning(self.fd.feof("set-substchar-warn", "Line {num}: Attempted to use character substitution, but \"substchar\" option is not enabled", num=line_number_debug if line_number_debug!=None else self.linenum()))
                # self.warnings['substchar']=False
        # substchar
        content=new_content
        if subst_chars:
            offset=0
            for match in re.finditer(substchar_pattern, content):
                pattern=match.group(1)
                if pattern==None or pattern.strip()=='': continue
                
                char_content=None
                # Match x,u,U formats
                m=re.match(r"^(x.{2}|u.{4}|U.{8})$", pattern)
                if m!=None:
                    # Convert to character
                    try: char_content=chr(int(m.string[1:], base=16))
                    except ValueError: 
                        if not silence_warn[2]: self.handle_warning(self.fd.feof("invalid-charcode-warn", "Line {num}: Invalid character code \"{name}\", not performing substitution", num=line_number_debug if line_number_debug!=None else self.linenum(), name=self.fmt(m.string[1:])))
                else:
                    if not silence_warn[2]: self.handle_warning(self.fd.feof("invalid-substchar-format-warn", "Line {num}: Invalid substchar format \"{name}\", not performing substitution", num=line_number_debug if line_number_debug!=None else self.linenum(), name=self.fmt(pattern)))
                if char_content!=None:
                    new_content=new_content[:match.start()+offset]+char_content+new_content[match.end()+offset:]
                    offset+=len(char_content)-(match.end()-match.start())
        return new_content
    def handle_linebounds(self, content: str, condition: Optional[bool]=None, preserve_indents: bool=True, allow_options: bool=True, debug_linenumber: Optional[int]=None, silence_warn: bool=False) -> Tuple[str, Optional[str]]:
        match=re.match(rf"^\|(?P<content>.*)\|(\s+(?P<options>[^\|]+)){'?' if allow_options else r'{0}'}$", content.strip())
        condition=self.global_options.get('linebounds')==True if condition==None else condition
        if condition==False or not content.strip().startswith("|"):
            # Linebounds warning
            if match!=None and not silence_warn and self.warnings.get('linebounds')!=False:
                self.handle_warning(self.fd.feof("set-linebounds-warn", "Line {num}: Attempted to use line boundaries, but \"linebounds\" option is not enabled", num=str(self.linenum() if debug_linenumber==None else debug_linenumber)))
                # self.warnings['linebounds']=False
            return (content, None)
        # Match pattern |...|
        if match!=None:
            text=match.group("content")
            if not preserve_indents: text=text.strip()
            options_str: Optional[str]=match.group("options")
            return (text, options_str)
        else:
            if not silence_warn:
                self.handle_error(self.fd.feof("linebounds-format-err", "Line {num}: Invalid line boundary format", num=str(self.linenum() if debug_linenumber==None else debug_linenumber)))
            return (content, None)
    def handle_set_variable(self, var_names: List[str], var_content: str, really_really_global: bool=False):
        # Parse content without substesc (subst variable content)
        var_content=self.parse_content(var_content, pure_name=True, preserve_indents=True)
        for name in var_names:
            # sanity check var_name
            if name=='ESC' or True in (char in name for char in self.substvar_banphrases):
                self.handle_error(self.fd.feof("bad-var-name-err", "Line {num}: \"{name}\" is not a valid variable name", name=self.fmt(name), num=self.linenum()))
            else:
                # set variable
                if really_really_global: self.really_really_global_variables[name]=var_content
                self.global_variables[name]=var_content
    def handle_begin_section(self, section_name: str):
        if section_name in self.parsed_sections: 
            self.handle_error(self.fd.feof("repeated-section-err", "Line {num}: Repeated {section} section", num=self.linenum(), section=section_name))
        self.section_parsing=True
        self.handle_setup_global_options()
    def handle_end_section(self, section_name: str):
        self.parsed_sections.append(section_name)
        self.section_parsing=False
        self.handle_setup_global_options()
    def handle_linenumber_range(self, begin: int, end: int) -> str:
        if begin==end: return str(end)
        else: return f"{begin}-{end}"
    def parse_content(self, content: str, pure_name: Literal[False,True,2]=False, preserve_indents: Optional[bool]=None, ignore_options: bool=False) -> str:
        return self.parse_content_with_options(content, [], pure_name, preserve_indents, ignore_options)[0]
    def parse_content_with_options(self, content: str, extra_options: List[str], pure_name: Literal[False,True,2]=False, preserve_indents: Optional[bool]=None, ignore_options: bool=False) -> Tuple[str, OptionsDict, OptionsDict]:
        if preserve_indents==None: preserve_indents=pure_name==False
        subst_options=self.content_subst_options if pure_name else self.subst_options
        # Don't show the same warnings for the same line
        h=hash((self.linenum(), content, pure_name))
        if h in self.parsed_lines:
            no_warn=True
        else:
            no_warn=False
            self.parsed_lines.add(h)

        # pure_name=2 disables line boundaries
        if pure_name!=2:
            target_content, options_str=self.handle_linebounds(content, preserve_indents=preserve_indents, silence_warn=no_warn)
        else: options_str=None; target_content=content
        if options_str!=None:
            options=self.parse_options(options_str.split(), merge_global_options=True,
                        allowed_options=subst_options+extra_options if not ignore_options else None,
                        ban_options=["linebounds"])
            inline_options=self.parse_options(options_str.split(), merge_global_options=False,
                        allowed_options=subst_options+extra_options if not ignore_options else None,
                        ban_options=["linebounds"])
        else:
            options=self.global_options
            inline_options={}
        target_content=self.handle_subst(target_content,
            subst_var=options.get("substvar")==True,
            subst_chars=pure_name==False and options.get("substchar")==True,
            subst_esc=pure_name==False and options.get("substesc")==True,
            # Don't show substchar/substesc warnings if not using char subst
            silence_warnings=True if no_warn else (False, pure_name!=False, pure_name!=False)
        )
        if not preserve_indents: target_content=target_content.strip()
        return (target_content, options, inline_options)
    def handle_setters(self, really_really_global: bool=False) -> bool:
        # Handle set_options and setvar
        phrases=self.get_current_line().split()
        setvar_match_old=re.fullmatch(r"setvar:(?P<name>.+)", phrases[0])
        if phrases[0].startswith('setvar['):
            setvar_match=re.match(r"^setvar\[(?P<names>.+?)\]:(?!\S+)", self.get_current_line().strip())
            if setvar_match!=None and len(setvar_match.group('names').split())>0:
                argc=len(setvar_match.group().split())
                self.check_enough_args(phrases, argc+1, disp=setvar_match.group(), check_processed=False)
                var_content=_globalvar.extract_content(self.get_current_line(), begin_phrase_count=argc)
                self.handle_set_variable(setvar_match.group('names').split(), var_content, really_really_global)
            else:
                self.handle_error(self.fd.feof("phrase-format-err", "Line {num}: Invalid format for \"{phrase}\"", phrase="setvar", num=self.linenum()))
        elif setvar_match_old!=None:
            self.check_enough_args(phrases, 2, check_processed=False)
            var_name=setvar_match_old.group('name')
            var_content=_globalvar.extract_content(self.get_current_line(), begin_phrase_count=1)
            self.handle_set_variable([var_name], var_content, really_really_global)
        elif phrases[0] in ("(set_options)", "set_options"):
            self.check_enough_args(phrases, 2)
            self.handle_set_global_options(' '.join(phrases[1:]).split(), really_really_global)
        elif phrases[0]=="(enable_subst)":
            self.check_extra_args(phrases, 1)
            self.handle_set_global_options(self.subst_options, really_really_global)
        elif phrases[0]=="(disable_subst)":
            self.check_extra_args(phrases, 1)
            self.handle_set_global_options([f"no{opt}" for opt in self.subst_options], really_really_global)
        else: return False
        return True
    
    ## sub-block processing functions

    def handle_block_input_splitlines(self, preserve_indents: bool, preserve_empty_lines: bool, end_phrase: str, disallow_other_options: bool=True, disable_char_subst: bool=False) -> List[str]:
        minspaces=math.inf
        blockinput_lines=[]
        line_numbers: List[int]=[] # Line number of each item in blockinput_lines
        begin_line_number=self.linenum()+1
        while self.lineindex<len(self.lines_data)-1:
            self.lineindex+=1
            # read line
            line=self.get_current_line()
            if line.strip()=="": # empty line
                if preserve_empty_lines:
                    blockinput_lines.append('')
                    line_numbers.append(self.linenum())
                continue
            if line.split()[0]==end_phrase: break
            # if preserve_indents, update minspaces
            if preserve_indents:
                ws_match=re.search(r"^\s+", line) # match leading whitespaces
                if ws_match==None: minspaces=0
                else:
                    # substitute \t with 8 spaces
                    leading_whitespace=ws_match.group()
                    leading_whitespace=re.sub(r"\t", " "*8, leading_whitespace)
                    # update line content
                    # replace \end_block with end_block
                    line=leading_whitespace+re.sub(r"^\\([\\]*)"+re.escape(end_phrase), r"\g<1>"+end_phrase, line.lstrip())
                    # update minspaces
                    minspaces=min(minspaces, len(leading_whitespace))
            else: # don't preserve whitespaces
                line=re.sub(r"^\\([\\]*)"+re.escape(end_phrase), r"\g<1>"+end_phrase, line.lstrip())
            # write to data
            blockinput_lines.append(line.rstrip())
            line_numbers.append(self.linenum())
        else: # File terminated without reaching end phrase
            self.handle_syntax_error(self.fd.feof("unterminated-content-block-err", "Line {num}: Unterminated content block", num=begin_line_number-1))
        # Record line numbers for callers that need to report errors on individual lines
        self.last_block_line_numbers=line_numbers
        # Return empty string if there are no lines
        if len(blockinput_lines)==0: return []

        # remove all whitespaces except common minspaces
        if preserve_indents:
            blockinput_lines=[re.sub(rf"^\s{{{minspaces}}}", "", line) for line in blockinput_lines]

        ## Parse options
        got_options=self.global_options
        def opt(name: str): return got_options.get(name)

        if len(self.get_current_line().split())>1:
            # Allowed/banned options
            ban_options=None; allowed_options=None
            if not disallow_other_options:
                ban_options=[]
                if not preserve_indents: ban_options+=self.lead_indent_options
                if disable_char_subst: ban_options+=self.char_subst_options
            else:
                allowed_options=[]
                if preserve_indents: allowed_options+=self.lead_indent_options
                if not disable_char_subst: allowed_options+=self.char_subst_options
                allowed_options+=self.content_subst_options
            got_options=self.parse_options(self.get_current_line().split()[1:],
                merge_global_options=True,
                allowed_options=allowed_options, ban_options=ban_options)

        for x in range(len(blockinput_lines)):
            line=blockinput_lines[x]
            # Process lead indent options
            if preserve_indents and opt("leadtabindents")!=None:
                line=re.sub(r"^", r"\t"*int(got_options['leadtabindents']), line)
            if preserve_indents and opt("leadspaces")!=None:
                line=re.sub(r"^", " "*int(got_options['leadspaces']), line)
            # Process linebounds
            ws_match=re.match(r"^(?P<spc>\s*)", line)
            assert ws_match!=None
            leading_whitespace=ws_match.groupdict()['spc']
            line=leading_whitespace+ \
                self.handle_linebounds(line.strip(), condition=opt("linebounds")==True, preserve_indents=preserve_indents, allow_options=False, debug_linenumber=line_numbers[x])[0]
            # Process subst options
            line=self.handle_subst(line, 
                    subst_var=opt("substvar")==True, 
                    subst_esc=opt("substesc")==True and not disable_char_subst,
                    subst_chars=opt("substchar")==True and not disable_char_subst,
                    silence_warnings=(False, disable_char_subst, disable_char_subst),
                    line_number_debug=str(line_numbers[x]))
            blockinput_lines[x]=line
        return blockinput_lines
    def handle_block_input(self, preserve_indents: bool, preserve_empty_lines: bool, end_phrase: str, line_separator: str='\n', disallow_other_options: bool=True, disable_char_subst: bool=False) -> str:
        blockinput_lines=self.handle_block_input_splitlines(preserve_indents, preserve_empty_lines, end_phrase, disallow_other_options, disable_char_subst)
        return line_separator.join(blockinput_lines)
    handle_entry=entry_block.handle_entry