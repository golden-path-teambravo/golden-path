package main

import "testing"

func TestGreeting(t *testing.T) {
	if greeting() != "Hello, Linkly!" {
		t.Fatal("Unexpected greeting")
	}
}
