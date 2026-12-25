package server

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/asciimoo/nogon/config"
	"github.com/asciimoo/nogon/server/model"
)

// AgenticOS platform JWT claims (HS256, aud="agenticos", typ="platform", sub=user.id).
type agenticosClaims struct {
	Sub   string `json:"sub"`
	Email string `json:"email"`
	Role  string `json:"role"`
	SID   string `json:"sid"`
	Typ   string `json:"typ"`
	Aud   any    `json:"aud"`
	Exp   int64  `json:"exp"`
}

func verifyAgenticosJWT(token, secret string) (*agenticosClaims, error) {
	parts := strings.Split(token, ".")
	if len(parts) != 3 {
		return nil, errors.New("invalid token format")
	}
	headerBytes, err := base64.RawURLEncoding.DecodeString(parts[0])
	if err != nil {
		return nil, errors.New("invalid token header")
	}
	var header struct {
		Alg string `json:"alg"`
	}
	if err := json.Unmarshal(headerBytes, &header); err != nil || header.Alg != "HS256" {
		return nil, errors.New("unsupported algorithm")
	}
	sig, err := base64.RawURLEncoding.DecodeString(parts[2])
	if err != nil {
		return nil, errors.New("invalid signature encoding")
	}
	mac := hmac.New(sha256.New, []byte(secret))
	mac.Write([]byte(parts[0] + "." + parts[1]))
	if !hmac.Equal(mac.Sum(nil), sig) {
		return nil, errors.New("invalid signature")
	}
	payloadBytes, err := base64.RawURLEncoding.DecodeString(parts[1])
	if err != nil {
		return nil, errors.New("invalid token payload")
	}
	var claims agenticosClaims
	if err := json.Unmarshal(payloadBytes, &claims); err != nil {
		return nil, errors.New("invalid claims")
	}
	if claims.Exp <= time.Now().Unix() {
		return nil, errors.New("token expired")
	}
	if claims.Typ != "" && claims.Typ != "platform" {
		return nil, errors.New("invalid token type")
	}
	if claims.Aud != nil {
		auds, ok := claims.Aud.([]any)
		if !ok {
			auds = []any{claims.Aud}
		}
		matched := false
		for _, a := range auds {
			if s, ok := a.(string); ok && s == "agenticos" {
				matched = true
			}
		}
		if !matched {
			return nil, errors.New("invalid audience")
		}
	}
	if claims.Sub == "" {
		return nil, errors.New("missing subject")
	}
	return &claims, nil
}

func csvContains(list, value string) bool {
	if value == "" {
		return false
	}
	for _, item := range strings.Split(list, ",") {
		if strings.EqualFold(strings.TrimSpace(item), value) {
			return true
		}
	}
	return false
}

func agenticosIsAdmin(cfg *config.Config, claims *agenticosClaims) bool {
	if csvContains(cfg.App.AgenticosAdminIDs, claims.Sub) || csvContains(cfg.App.AgenticosAdminEmails, claims.Email) {
		return true
	}
	return claims.Role == "admin" || claims.Role == "super_admin"
}

// serveAgenticosSSO exchanges a verified AgenticOS platform JWT for a local
// Nogon web session, auto-provisioning a private user bound to the platform ID.
func serveAgenticosSSO(c *webContext) {
	secret := c.Config.App.AgenticosJWTSecret
	if secret == "" {
		http.Error(c.Response, "AgenticOS SSO is not configured", http.StatusServiceUnavailable)
		return
	}
	var req struct {
		Token string `json:"token"`
	}
	if !decodeRequestJSON(c, &req) {
		return
	}
	claims, err := verifyAgenticosJWT(req.Token, secret)
	if err != nil {
		http.Error(c.Response, "invalid AgenticOS token: "+err.Error(), http.StatusUnauthorized)
		return
	}
	if _, err := strconv.ParseUint(claims.Sub, 10, 64); err != nil {
		http.Error(c.Response, "invalid AgenticOS user id", http.StatusUnauthorized)
		return
	}
	oauthID := "agenticos:" + claims.Sub
	username := "aos_" + claims.Sub
	user, err := model.GetUserByOAuthID(oauthID)
	if err != nil || user == nil {
		user, err = model.CreateOAuthUser(username, oauthID)
		if err != nil {
			serve500(c)
			return
		}
	}
	if agenticosIsAdmin(c.Config, claims) {
		user, err = model.SyncOAuthAdmin(oauthID, true)
		if err != nil {
			serve500(c)
			return
		}
	}
	if saveLoginSession(c, user) {
		c.JSON(map[string]any{"ok": true, "username": user.Username, "is_admin": user.IsAdmin})
	}
}
