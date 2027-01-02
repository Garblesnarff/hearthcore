# HearthguardOrders (WoW 3.3.5a Addon)

Live **2-way** guild crafting work orders panel for WoW 3.3.5a, synced directly with `acore_characters.companion_work_orders` and the Azeroth Watch dashboard via native `HGOrders` addon messages (no external sync script or `/reload` required).

## Install on Laptop
1. Copy the `HearthguardOrders` folder into your WoW 3.3.5a client's `Interface\AddOns\` directory:
   ```
   <WoW 3.3.5a>\Interface\AddOns\HearthguardOrders\
       HearthguardOrders.toc
       HearthguardOrders.lua
   ```
2. Log in on Wonky (ensure **Hearthguard Orders** is checked in the AddOns menu).
3. Click the draggable **HG Orders** button near your minimap or type `/orders` (`/hgo`).

## Usage
- **All / My Claims / Open:** Filter active guild work orders.
- **Claim / Drop:** Claim an open order so bots don't duplicate it (updates dashboard immediately).
- **Craft:** With your profession window open, automatically selects the matching recipe.
- **Mail:** With a mailbox open, switches to Send Mail and pre-fills the requester's name & the subject `Guild work order`. Keep that subject: the bots collect only mail with exactly this text.
- **Done:** Use it after you send the mail. Works for an open order or your own claim. Marks the order `delivered` in `companion_work_orders` — clears it from both the addon and the Azeroth Watch dashboard immediately.
