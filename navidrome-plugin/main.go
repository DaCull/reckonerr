// A Navidrome plugin that puts reckonerr behind a player's Instant Mix or radio button. It
// passes requests for similar songs on to reckonerr, and reports what's being played, so that
// what was skipped isn't in the next answer. All the thinking happens in reckonerr.
//
// It uses Navidrome's plugin interface directly (plugins/README.md there), so that this
// file and Extism's small library are all there is to review.
package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/extism/go-pdk"
)

const (
	nextTimeoutMs  = 26_000 // Navidrome gives a plugin 30 seconds; reckonerr answers within 22
	heardTimeoutMs = 5_000
	longest        = 200 // of what reckonerr says, in Navidrome's log
)

func main() {}

// -- talking to reckonerr --------------------------------------------------------------

//go:wasmimport extism:host/user http_send
func httpSend(uint64) uint64

type request struct {
	Method    string            `json:"method"`
	URL       string            `json:"url"`
	Headers   map[string]string `json:"headers"`
	NoFollow  bool              `json:"noFollowRedirects"` // the key would go along
	Body      []byte            `json:"body"`
	TimeoutMs int32             `json:"timeoutMs"`
}

type response struct {
	Result *struct {
		StatusCode int32  `json:"statusCode"`
		Body       []byte `json:"body"`
	} `json:"result"`
	Error string `json:"error"`
}

// post sends something to reckonerr. The status is 0 if it couldn't be reached.
func post(path string, what any, timeoutMs int32, answer any) (int32, error) {
	address, _ := pdk.GetConfig("address")
	key, _ := pdk.GetConfig("api_key")
	if address == "" || key == "" {
		return 0, errors.New("the plugin needs reckonerr's address and an API key in its settings")
	}
	body, err := json.Marshal(what)
	if err != nil {
		return 0, err
	}
	asked, err := json.Marshal(map[string]request{"request": {
		Method:    "POST",
		URL:       strings.TrimRight(address, "/") + path,
		Headers:   map[string]string{"Content-Type": "application/json", "X-Api-Key": key},
		NoFollow:  true,
		Body:      body,
		TimeoutMs: timeoutMs,
	}})
	if err != nil {
		return 0, err
	}
	in := pdk.AllocateBytes(asked)
	defer in.Free()
	out := pdk.FindMemory(httpSend(in.Offset()))
	var got response
	if err := json.Unmarshal(out.ReadBytes(), &got); err != nil {
		return 0, err
	}
	if got.Error != "" || got.Result == nil {
		return 0, fmt.Errorf("reckonerr can't be reached: %s", got.Error)
	}
	if code := got.Result.StatusCode; code != 200 {
		var said struct {
			Error string `json:"error"`
		}
		_ = json.Unmarshal(got.Result.Body, &said)
		if len(said.Error) > longest {
			said.Error = strings.ToValidUTF8(said.Error[:longest], "") + "..."
		}
		return code, fmt.Errorf("reckonerr answered %d: %s", code, said.Error)
	}
	return 200, json.Unmarshal(got.Result.Body, answer)
}

// -- songs like this one -----------------------------------------------------------------

type similar struct {
	ID       string `json:"id"`
	Name     string `json:"name"`
	Artist   string `json:"artist"`
	MBID     string `json:"mbid"`
	Count    int32  `json:"count"`
	Username string `json:"username"`
}

type song struct {
	ID     string `json:"id"`
	Name   string `json:"name"`
	Artist string `json:"artist"`
}

// next answers with reckonerr's songs, or with none: then Navidrome asks its next agent.
func next(kind string) int32 {
	var asked similar
	if err := pdk.InputJSON(&asked); err != nil {
		pdk.SetError(err)
		return 1
	}
	songs := []song{}
	if asked.Username != "" { // else there's nobody to choose for
		what := map[string]any{"account": asked.Username, "kind": kind, "id": asked.ID,
			"title": asked.Name, "artist": asked.Artist, "count": asked.Count}
		switch kind {
		case "artist":
			what["artist"] = asked.Name
		case "song":
			what["mbid"] = asked.MBID
		}
		var got struct {
			Songs []struct{ ID, Title, Artist string }
		}
		if _, err := post("/api/v1/live/next", what, nextTimeoutMs, &got); err != nil {
			pdk.Log(pdk.LogWarn, "no songs from reckonerr this time: "+err.Error())
		}
		for _, s := range got.Songs {
			songs = append(songs, song{s.ID, s.Title, s.Artist})
		}
	}
	if err := pdk.OutputJSON(map[string]any{"songs": songs}); err != nil {
		pdk.SetError(err)
		return 1
	}
	return 0
}

//go:wasmexport nd_get_similar_songs_by_track
func byTrack() int32 { return next("song") }

//go:wasmexport nd_get_similar_songs_by_album
func byAlbum() int32 { return next("album") }

//go:wasmexport nd_get_similar_songs_by_artist
func byArtist() int32 { return next("artist") }

// -- what's being played -------------------------------------------------------------------

type report struct {
	Username string `json:"username"`
	Track    struct {
		ID       string  `json:"id"`
		Title    string  `json:"title"`
		Artist   string  `json:"artist"`
		Duration float64 `json:"duration"`
	} `json:"track"`
	State        string  `json:"state"`
	PositionMs   int64   `json:"positionMs"`
	PlaybackRate float64 `json:"playbackRate"`
	PlayerID     string  `json:"playerId"`
}

//go:wasmexport nd_scrobbler_playback_report
func playbackReport() int32 {
	var r report
	if err := pdk.InputJSON(&r); err != nil {
		pdk.SetError(err)
		return 1
	}
	what := map[string]any{
		"account":  r.Username,
		"player":   r.PlayerID,
		"state":    r.State,
		"position": float64(r.PositionMs) / 1000,
		"rate":     r.PlaybackRate,
		"song":     map[string]any{"id": r.Track.ID, "title": r.Track.Title, "artist": r.Track.Artist, "length": r.Track.Duration},
	}
	var nothing struct{}
	if code, err := post("/api/v1/live/heard", what, heardTimeoutMs, &nothing); err != nil && code != 404 {
		// (404: someone who doesn't use reckonerr.) It isn't worth a retry: the next report says more
		pdk.Log(pdk.LogWarn, "reckonerr didn't get a report: "+err.Error())
	}
	return 0
}

// Navidrome wants all four of these from a plugin that hears what's played.

//go:wasmexport nd_scrobbler_is_authorized
func isAuthorized() int32 {
	if err := pdk.OutputJSON(true); err != nil {
		pdk.SetError(err)
		return 1
	}
	return 0
}

//go:wasmexport nd_scrobbler_now_playing
func nowPlaying() int32 { return 0 }

//go:wasmexport nd_scrobbler_scrobble
func scrobble() int32 { return 0 }
