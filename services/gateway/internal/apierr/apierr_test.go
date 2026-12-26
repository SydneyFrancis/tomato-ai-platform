package apierr

import (
	"net/http/httptest"
	"strings"
	"testing"
)

func TestWriteUsesTheOpenAIShape(t *testing.T) {
	for status, kind := range map[int]string{
		400: "invalid_request_error", 401: "authentication_error", 403: "permission_error", 429: "rate_limit_error", 502: "api_error",
	} {
		w := httptest.NewRecorder()
		Write(w, status, "some_code", `say "hi"`)
		want := `{"error":{"message":"say \"hi\"","type":"` + kind + `","code":"some_code"}}`
		if w.Code != status || strings.TrimSpace(w.Body.String()) != want || w.Header().Get("Content-Type") != "application/json" {
			t.Errorf("status %d: got %d %s", status, w.Code, w.Body)
		}
	}
}
