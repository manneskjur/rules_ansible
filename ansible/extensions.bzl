"""The module extensions."""

load("//ansible/private:collections.bzl", _ansible = "ansible")
load("//ansible/private:python.bzl", _controller = "controller")

ansible = _ansible
controller = _controller
