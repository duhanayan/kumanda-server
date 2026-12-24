"""Rune pages of the simulated client.

Besides the player's own pages the real client keeps temporary pages that it makes and removes by itself. What the
recordings show of that is reproduced here:
- entering a quick play (Swiftplay) lobby removes the temporary pages and makes one per slot champion, the last
  one current;
- asking for a champion's quick play runes (`quick-play-selections`) makes the temporary page "<Champion> -
  <Keystone>" for it, if there is none, and makes it current (seen as a side effect of the recorder's own reads;
  which of its three rune reads triggers it is not known, this one returns exactly that page's runes);
- champion select starting and a game starting remove every temporary page; if the current page was one of them
  there is no current page until one is chosen (404).
"""

import copy
import json

from fakeclient import seed
from fakeclient.core import DESCRIBED, NO_CONTENT, RECORDED, UNVERIFIED, route, rpc_error


class PerksMixin:
    def _init_perks(self):
        self.pages = seed.rune_pages()
        self._page_example = copy.deepcopy(self.pages[0])
        self.owned_page_count = seed.fresh("/lol-perks/v1/inventory")["ownedPageCount"]
        self.reject_temporary_pages = False  # tests: make the client refuse writes to temporary pages

    # -- model ---------------------------------------------------------------------------------------------------------
    def _page_fill(self, page):
        """Derived fields of a page (names, icons) from the rune catalog, like the client fills them."""
        perks, styles = seed.perks(), seed.styles()
        ids = page["selectedPerkIds"]

        def ui(pid):
            p = perks.get(pid) or {}
            return {"iconPath": p.get("iconPath", ""), "id": pid, "name": p.get("name", ""),
                    "slotType": p.get("slotType", ""), "styleId": p.get("styleId", 0)}
        primary, sub = styles.get(page["primaryStyleId"]) or {}, styles.get(page["subStyleId"]) or {}
        keystone = ids[0] if ids else 0
        folder = "/lol-game-data/assets/v1/perk-images/Styles/"

        def icon(style):
            name = style.get("name", "")
            return f"{folder}{name}/{name.lower()}_icon_16.svg" if name else ""
        # The background has a picture per keystone the tree knows, else the tree's own (recorded: k0).
        asset = f"p{page['primaryStyleId']}_s{page['subStyleId']}_k"
        background = (primary.get("assetMap") or {}).get(f"{asset}{keystone}") or (
            f"{folder}{primary.get('name', '')}/{asset}0.jpg" if primary else "")
        page.update(
            uiPerks=[ui(i) for i in ids], pageKeystone=ui(keystone) if ids else self._page_example["pageKeystone"],
            primaryStyleName=primary.get("name", ""), primaryStyleIconPath=icon(primary),
            secondaryStyleName=sub.get("name", ""), secondaryStyleIconPath=icon(sub), tooltipBgPath=background,
            isValid=len(ids) == 9 and bool(primary) and bool(sub))
        return page

    def _new_page(self, **values):
        page = copy.deepcopy(self._page_example)
        page.update(id=self.rng.randrange(100000000, 2000000000), current=False, isActive=False, isTemporary=False,
                    isDeletable=True, isEditable=True, lastModified=self.epoch_ms(), quickPlayChampionIds=[],
                    recommendationChampionId=0, recommendationIndex=-1, runeRecommendationId="",
                    isRecommendationOverride=False, autoModifiedSelections=[])
        page.update(values)
        return self._page_fill(page)

    def _temporary_pages(self):
        return [p for p in self.pages if p["isTemporary"]]

    def _pages_dto(self):
        active = self._cs() is not None  # recorded: not while a cancelled custom champion select runs on unseen
        out = []
        for order, p in enumerate(self._temporary_pages(), 2):
            out.append({**copy.deepcopy(p), "order": order, "isActive": bool(p["current"] and active)})
        out += [{**copy.deepcopy(p), "isActive": bool(p["current"] and active)}
                for p in self.pages if not p["isTemporary"]]
        return out

    def _inventory(self):
        custom = sum(1 for p in self.pages if not p["isTemporary"])
        return {"canAddCustomPage": custom < self.owned_page_count, "customPageCount": custom,
                "isCustomPageCreationUnlocked": True, "ownedPageCount": self.owned_page_count}

    def _make_current(self, page):
        for p in self.pages:
            p["current"] = p is page

    def _pages_changed(self, current=True):
        self.announce("/lol-perks/v1/pages")
        self.emit("/lol-perks/v1/inventory", "Update", self._inventory())
        if current:
            self._current_changed()

    def _current_changed(self):
        self.announce("/lol-perks/v1/currentpage")
        self.emit("/lol-perks/v1/rune-recommender-auto-select", "Update", False)

    def _recommended(self, champion, position, map_id):
        pages = seed.recommended_pages(position, map_id)
        for p in pages:
            p["recommendationChampionId"] = champion
            if position != "NONE" and map_id != 12:
                p["position"] = position
        return pages

    def _quickplay_selection(self, champion, position):
        """The runes the client puts into a quick play slot: {perkIds, perkStyle, perkSubStyle}."""
        for slot in self.quickplay_slots:
            if slot["championId"] == champion and slot["positionPreference"] == position and slot["perks"]:
                return json.loads(slot["perks"])
        rec = self._recommended(champion, position, 11)[1]
        return {"perkIds": [p["id"] for p in rec["perks"]], "perkStyle": rec["primaryPerkStyleId"],
                "perkSubStyle": rec["secondaryPerkStyleId"]}

    def _temporary_for(self, champion, selection, quickplay):
        name = (seed.champions().get(champion) or {}).get("name", str(champion))
        keystone = (seed.perks().get(selection["perkIds"][0]) or {}).get("name", "")
        rec = next((r for r in seed.recommended_pages("NONE", 11)
                    if [p["id"] for p in r["perks"]] == selection["perkIds"]), None)
        return self._new_page(
            name=f"{name} - {keystone}", isTemporary=True, isDeletable=not quickplay,
            primaryStyleId=selection["perkStyle"], subStyleId=selection["perkSubStyle"],
            selectedPerkIds=list(selection["perkIds"]), quickPlayChampionIds=[champion] if quickplay else [],
            recommendationChampionId=0 if quickplay else champion,
            runeRecommendationId="" if quickplay or rec is None else rec.get("recommendationId", ""))

    def _perks_drop_temporary(self):
        """Champion select or a game starts: the temporary pages go."""
        gone = self._temporary_pages()
        if not gone:
            return
        self.pages = [p for p in self.pages if not p["isTemporary"]]
        self._pages_changed(current=any(p["current"] for p in gone))

    def _perks_enter_quickplay(self):
        if self._temporary_pages():
            self.pages = [p for p in self.pages if not p["isTemporary"]]
        self._pages_changed(current=False)
        self.announce("/lol-perks/v1/pages")

    def _perks_quickplay_pages(self):
        for slot in self.quickplay_slots:
            if not slot.get("championId") or not slot.get("perks"):
                continue
            page = self._temporary_for(slot["championId"], json.loads(slot["perks"]), quickplay=True)
            self.pages.insert(len(self._temporary_pages()), page)
            self._make_current(page)
            self._pages_changed()
        self.announce("/lol-perks/v1/pages")

    # -- endpoints -----------------------------------------------------------------------------------------------------
    @route("GET", "/lol-perks/v1/pages", "Rune pages: the client's temporary pages first, then the player's.",
           RECORDED)
    def get_pages(self, req):
        return 200, self._pages_dto()

    @route("GET", "/lol-perks/v1/currentpage", "The current page; 404 \"Perk Page not found.\" when there is none "
           "(after champion select or a game removed the temporary page that was current).", RECORDED)
    def get_current_page(self, req):
        page = next((p for p in self._pages_dto() if p["current"]), None)
        return (200, page) if page else rpc_error(404, "Perk Page not found.")

    @route("PUT", "/lol-perks/v1/currentpage", "Makes a page current; the body is the bare page id. 201 without a "
           "body.", RECORDED)
    def put_current_page(self, req):
        page = next((p for p in self.pages if p["id"] == req.body), None)
        if page is None:
            return rpc_error(404, "Perk Page not found.")  # unverified
        changed = not page["current"]
        self._make_current(page)
        if changed:
            self.announce("/lol-perks/v1/pages")
        self._current_changed()
        return 201, None

    @route("GET", "/lol-perks/v1/inventory", "How many pages the player owns and whether one can be added.", RECORDED)
    def get_inventory(self, req):
        return 200, self._inventory()

    def _page_from_body(self, page, body):
        for key in ("name", "primaryStyleId", "subStyleId", "selectedPerkIds", "isTemporary", "recommendationIndex",
                    "isRecommendationOverride", "recommendationChampionId", "runeRecommendationId"):
            if key in body:
                page[key] = copy.deepcopy(body[key])
        page["lastModified"] = self.epoch_ms()
        self._page_fill(page)
        if body.get("current"):
            self._make_current(page)

    @route("POST", "/lol-perks/v1/pages", "Makes a page and answers it. A page of the player's own needs a free "
           "slot (the error for none is unverified).", DESCRIBED)
    def post_page(self, req):
        body = req.body if isinstance(req.body, dict) else {}
        temporary = bool(body.get("isTemporary"))
        if temporary and self.reject_temporary_pages:
            return rpc_error(400, "Temporary pages are not accepted.")
        if not temporary and not self._inventory()["canAddCustomPage"]:
            return rpc_error(400, "Max pages reached")
        if not isinstance(body.get("selectedPerkIds"), list) or not body.get("primaryStyleId"):
            return rpc_error(400, "Invalid perk page")
        page = self._new_page(name=str(body.get("name") or "Rune Page"), isTemporary=temporary)
        if temporary:
            self.pages.insert(len(self._temporary_pages()), page)
        else:
            page["order"] = max([p["order"] for p in self.pages if not p["isTemporary"]] or [0]) + 1
            self.pages.append(page)
        self._page_from_body(page, body)
        self._pages_changed(current=bool(body.get("current")))
        return 200, next(p for p in self._pages_dto() if p["id"] == page["id"])

    @route("PUT", "/lol-perks/v1/pages/{id}", "Changes a page. 201 (status unverified).", UNVERIFIED)
    def put_page(self, req):
        page = next((p for p in self.pages if p["id"] == req.int_param("id")), None)
        body = req.body if isinstance(req.body, dict) else {}
        if page is None:
            return rpc_error(404, "Perk Page not found.")
        if not page["isEditable"] or (page["isTemporary"] and self.reject_temporary_pages):
            return rpc_error(400, "Perk Page is not editable.")
        self._page_from_body(page, {k: v for k, v in body.items() if k != "isTemporary"})
        self._pages_changed(current=bool(body.get("current")))
        return 201, None

    @route("DELETE", "/lol-perks/v1/pages/{id}", "Deletes a page. 204.", UNVERIFIED)
    def delete_page(self, req):
        page = next((p for p in self.pages if p["id"] == req.int_param("id")), None)
        if page is None:
            return rpc_error(404, "Perk Page not found.")
        self.pages.remove(page)
        if page["current"]:
            own = [p for p in self.pages if not p["isTemporary"]]
            if own:
                self._make_current(own[0])
        self._pages_changed(current=page["current"])
        return NO_CONTENT

    @route("GET", "/lol-perks/v1/perks", "Every rune.", RECORDED)
    def get_perks(self, req):
        return self.static("/lol-perks/v1/perks")

    @route("GET", "/lol-perks/v1/styles", "The rune trees.", RECORDED)
    def get_styles(self, req):
        return self.static("/lol-perks/v1/styles")

    @route("GET", "/lol-perks/v1/recommended-champion-positions", "Usual roles per champion.", RECORDED)
    def get_recommended_positions(self, req):
        return self.static("/lol-perks/v1/recommended-champion-positions")

    @route("GET", "/lol-perks/v1/recommended-pages/champion/{championId}/position/{position}/map/{mapId}",
           "Recommended rune pages. The recorded pages (Annie's: map 11 with and without a role, map 12) are served "
           "for every champion with the champion id replaced.", RECORDED)
    def get_recommended_pages(self, req):
        champion, map_id = req.int_param("championId"), req.int_param("mapId")
        if champion not in seed.champions() or map_id is None:
            return 200, []  # unverified
        return 200, self._recommended(champion, req.params["position"].upper(), map_id)

    @route("GET", "/lol-perks/v1/quick-play-selections/champion/{championId}/position/{position}",
           "Recommended runes for a quick play slot, as JSON text inside a JSON string. Side effect seen on the real "
           "client: a temporary page for the champion appears and becomes current.", RECORDED)
    def get_quickplay_selection(self, req):
        champion = req.int_param("championId")
        if champion not in seed.champions():
            return 200, ""  # unverified
        selection = self._quickplay_selection(champion, req.params["position"].upper())
        if not any(champion in (p["recommendationChampionId"], *p["quickPlayChampionIds"])
                   for p in self._temporary_pages()):
            page = self._temporary_for(champion, selection, quickplay=False)
            self.pages.insert(len(self._temporary_pages()), page)
            self._make_current(page)
            self._pages_changed()
        return 200, json.dumps(selection, separators=(",", ":"))
