"""A form generated from domdiv's own argparse parser, exposing (almost) every option.

On submit the form is turned back into a command line and run through
config_options.parse_opts, so defaults, types and validation all come from domdiv.
"""

import argparse
import contextlib
import io

import wtforms.fields as wtf_fields
from domdiv import config_options, db
from domdiv_form import generate_pdf
from flask_wtf import FlaskForm
from loguru import logger
from reportlab.lib.units import cm
from wtforms.validators import NumberRange, Optional, ValidationError

# Paths, debugging/CLI-only options, and options the server pins.
EXCLUDED = {
    "help",
    "outfile",
    "font_dir",
    "cardlist",
    "c",
    "w",
    "log_level",
    "info",
    "info_all",
    "preview",
    "preview_resolution",
    "tab_artwork_resolution",
}
MAX_PAPER_CM = 150  # fits A0 and B0


def _parse_papersize(value):
    size = config_options.parse_papersize(value)
    if max(size) > MAX_PAPER_CM * cm:
        raise ValueError(f"Paper can be at most {MAX_PAPER_CM}cm wide and high")
    return size


# Untyped options only get a text box when listed here, so a future path option is never exposed by
# accident. Each is checked with the domdiv function that later parses it.
FREE_TEXT = {
    "papersize": _parse_papersize,
    "size": lambda v: config_options.parse_cardsize(v, False),
    "minmargin": config_options.parse_dimensions,
}
# domdiv accepts any finite number, these are the values that make sense on paper. The cap on
# include_blanks also keeps generation within the lambda's time limit.
LIMITS = {
    "include_blanks": NumberRange(0, 100),
    "num_pages": NumberRange(-1, 1000),
    "tab_number": NumberRange(1, 20),
    "tabwidth": NumberRange(0.5, 30),
    "tabheight": NumberRange(0, 30),
    "head_height": NumberRange(0, 30),
    "tail_height": NumberRange(0, 30),
    "tab_artwork_opacity": NumberRange(0, 1),
    "thickness": NumberRange(0.1, 20),
    "notch_length": NumberRange(0, 10),
    "notch_height": NumberRange(0, 10),
    "linewidth": NumberRange(0, 10),
    "cropmarkLength": NumberRange(0, 5),
    "cropmarkSpacing": NumberRange(0, 5),
    "vertical_gap": NumberRange(0, 10),
    "horizontal_gap": NumberRange(0, 10),
    "front_offset": NumberRange(-500, 500),
    "front_offset_height": NumberRange(-500, 500),
    "back_offset": NumberRange(-500, 500),
    "back_offset_height": NumberRange(-500, 500),
}

_official, _fan = db.get_expansions()
_types = db.get_types()
# Free-form list options get a multi-select with choices from the card db; others are skipped.
LIST_CHOICES = {
    "expansions": _official,
    "fan": _fan,
    "exclude_expansions": _official + _fan,
    "group_global": db.get_global_groups()[0],
    "only_type_any": _types,
    "only_type_all": _types,
}


def _flag(action):
    return max(action.option_strings, key=len)


def _parses_with(parse):
    def check(form, field):
        if field.data not in (None, ""):
            try:
                parse(field.data)
            except (ValueError, argparse.ArgumentTypeError) as e:
                raise ValidationError(str(e) or f"Invalid value {field.data}")

    return check


def _field(action):
    kw = dict(
        label=_flag(action),
        description=(action.help or "").replace("%%", "%"),
    )
    choices = action.choices or LIST_CHOICES.get(action.dest)
    if isinstance(action, argparse._StoreTrueAction):
        return wtf_fields.BooleanField(default=False, **kw)
    if choices:
        choices = [(str(c), str(c)) for c in choices]
        if isinstance(action, argparse._AppendAction):
            return wtf_fields.SelectMultipleField(
                choices=choices, render_kw={"size": min(len(choices), 10)}, **kw
            )
        if action.default is None:
            return wtf_fields.SelectField(
                choices=[("", "(not set)")] + choices, default="", **kw
            )
        return wtf_fields.SelectField(
            choices=choices, default=str(action.default), **kw
        )
    if isinstance(action, argparse._AppendAction):
        return None
    limits = [LIMITS[action.dest]] if action.dest in LIMITS else []
    if action.type is int:
        return wtf_fields.IntegerField(
            default=action.default,
            validators=[Optional(), *limits],
            **kw,
        )
    if action.type in (float, config_options.finite_float, config_options.tab_width):
        # check with domdiv's own type so e.g. nan/inf get an inline error
        return wtf_fields.FloatField(
            default=action.default,
            validators=[
                Optional(),
                _parses_with(lambda v: action.type(str(v))),
                *limits,
            ],
            **kw,
        )
    if action.dest in FREE_TEXT:
        return wtf_fields.StringField(
            default=action.default,
            validators=[_parses_with(FREE_TEXT[action.dest])],
            **kw,
        )
    return None


class AdvancedDomDivForm(FlaskForm):
    # (title, description, [field names]) per argparse group, for the template
    groups = []
    actions = {}

    def __init__(self, *args, font_dir=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.font_dir = font_dir

    def argv(self):
        argv = []
        for dest, action in self.actions.items():
            value = self[dest].data
            # select values are strings, so compare those to the default as strings
            if value in (None, "", [], False) or value in (
                action.default,
                str(action.default),
            ):
                continue
            flag = _flag(action)
            if isinstance(action, argparse._StoreTrueAction):
                argv.append(flag)
            elif action.nargs == "*":
                argv += [flag, *value]
            elif isinstance(action, argparse._AppendAction):
                argv += [f"{flag}={v}" for v in value]
            else:
                # --flag=value so a value starting with '-' can't be read as another option
                argv.append(f"{flag}={value}")
        return argv

    def options(self):
        """Parse the form as a command line; raises ValueError with argparse's message on bad input."""
        argv = self.argv()
        logger.info(f"advanced form argv: {argv}")
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                options = config_options.parse_opts(argv)
        except SystemExit:
            raise ValueError(err.getvalue().strip().splitlines()[-1])
        # force dpi due to lambda return size constraints
        options.tab_artwork_resolution = 300
        if self.font_dir:
            options.font_dir = self.font_dir
        return config_options.clean_opts(options)

    def generate(self, num_pages=None, **kwargs):
        options = self.options()
        if num_pages is not None:
            options.num_pages = num_pages
        return generate_pdf(options)


for _group in config_options.build_parser()._action_groups:
    _names = []
    for _action in _group._group_actions:
        if _action.dest in EXCLUDED:
            continue
        _f = _field(_action)
        if _f is None:
            logger.warning(f"advanced form: no field for {_action.dest}")
            continue
        setattr(AdvancedDomDivForm, _action.dest, _f)
        AdvancedDomDivForm.actions[_action.dest] = _action
        _names.append(_action.dest)
    if _names:
        AdvancedDomDivForm.groups.append(
            (_group.title, _group.description or "", _names)
        )


if __name__ == "__main__":
    # self-check: python advanced_form.py
    from flask import Flask

    app = Flask(__name__)
    app.config.update(SECRET_KEY="x", WTF_CSRF_ENABLED=False)
    data = {
        "expansions": ["dominion2ndEdition", "intrigue2ndEdition"],
        "cost": ["tab", "body-top"],
        "tab_side": "left",
        "tab_number": "1",
        "rotate": "90",
        "cropmarks": "y",
    }
    with app.test_request_context("/", method="POST", data=data):
        form = AdvancedDomDivForm()
        assert form.validate(), form.errors
        options = form.options()
        assert options.tab_number == 1 and options.rotate == 90 and options.cropmarks
        assert form.generate(num_pages=1).getvalue().startswith(b"%PDF")
    with app.test_request_context("/", method="POST", data={}):
        form = AdvancedDomDivForm()
        assert form.argv() == []
        assert form.validate(), form.errors
    assert LIMITS.keys() <= AdvancedDomDivForm.actions.keys()
    for bad in [
        {"size": "-c /x"},
        {"papersize": "gibberish"},
        {"minmargin": "1"},
        {"include_blanks": "1000"},
        {"linewidth": "nan"},
        {"front_offset": "-inf"},
        {"tabwidth": "0.1"},
        {"linewidth": "1000"},
        {"tabheight": "-5"},
        {"papersize": "1000x1000"},
    ]:
        with app.test_request_context("/", method="POST", data=bad):
            assert not AdvancedDomDivForm().validate(), bad
    with app.test_request_context("/", method="POST", data={"papersize": "2x2"}):
        form = AdvancedDomDivForm()
        assert form.validate()
        try:
            form.generate(num_pages=1)
            raise AssertionError("expected a 'does not fit' error")
        except ValueError as e:
            assert "don't fit" in str(e), e
    print("ok")
