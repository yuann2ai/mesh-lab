//go:build !windows

package main

import "os/exec"

func platformCommand(c *exec.Cmd) {}
