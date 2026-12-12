<template lang="pug">
.c-grid-schedule-wrapper
	grid-schedule(
		v-for="group in gridGroups",
		ref="gridSchedules",
		:key="group.days.join('-')",
		:sessions="group.sessions",
		:rooms="group.rooms",
		:currentDay="currentDay",
		:now="now",
		:hasAmPm="hasAmPm",
		:timezone="timezone",
		:locale="locale",
		:scrollParent="scrollParent",
		:favs="favs",
		:showFavCount="showFavCount",
		:onHomeServer="onHomeServer",
		:disableAutoScroll="disableAutoScroll",
		:forceScrollDay="forceScrollDay",
		:pendingGoToNow="pendingGoToNow",
		:density="density",
		:timeDensityMinutes="timeDensityMinutes"
		@changeDay="$emit('changeDay', $event)",
		@fav="$emit('fav', $event)",
		@unfav="$emit('unfav', $event)"
	)
</template>
<script>
import GridSchedule from './GridSchedule'
import { daysOccupiedBySession } from '../utils'

export default {
	components: { GridSchedule },
	props: {
		sessions: Array,
		rooms: Array,
		favs: {
			type: Array,
			default () {
				return []
			}
		},
		days: Array,
		currentDay: String,
		now: Object,
		timezone: String,
		locale: String,
		hasAmPm: Boolean,
		scrollParent: Element,
		onHomeServer: Boolean,
		showFavCount: {
			type: Boolean,
			default: false,
		},
		disableAutoScroll: Boolean,
		pendingGoToNow: Boolean,
		forceScrollDay: { type: Number, default: 0 },
		density: {
			type: String,
			default: 'default'
		},
		timeDensityMinutes: {
			type: Number,
			default: 30
		}
	},
	computed: {
		gridGroups () {
			/*
				Life was fine and we only had a single big grid for the grid schedule, and then ~~the Fire Nation attacked~~
				we had some conferences that e.g. had only workshops on the first day, but had the workshop rooms all the way to the
				right to keep the main program front and center. The first day would look near-empty and require side-scrolling to
				see the workshop rooms.
				So now we’re grouping days in order to avoid this problem. gridGroups contain one or multiple consecutive days and
				will show the same rooms across those days.
			*/

			// First pass: create groups of one day and put all sessions into their day(s)
			const dayToSessions = new Map();
			for (const session of this.sessions) {
				for (const dayKey of daysOccupiedBySession(session, this.timezone)) {
					if (!dayToSessions.has(dayKey)) {
						dayToSessions.set(dayKey, []);
					}
					dayToSessions.get(dayKey).push(session);
				}
			}

			const initialGroups = Array.from(dayToSessions.keys()).map((day) => ({
				days: [day],
				sessions: new Set(dayToSessions.get(day)),
				rooms: new Set(dayToSessions.get(day).map((session) => session.room)),
			}));

			// Second pass: merge consecutive groups if they share sessions or their set of rooms is exactly the same
			const mergedGroups = [];
			for (const group of initialGroups) {
				const lastGroup = mergedGroups[mergedGroups.length - 1];
				if (!lastGroup) {
					mergedGroups.push(group);
					continue;
				}
				const hasSharedSessions = group.sessions.intersection(lastGroup.sessions).size > 0;
				const hasSameRooms = group.rooms.symmetricDifference(lastGroup.rooms).size === 0;
				if (hasSharedSessions || hasSameRooms) {
					lastGroup.days.push(...group.days);
					lastGroup.sessions = new Set([...lastGroup.sessions, ...group.sessions]);
					lastGroup.rooms = new Set([...lastGroup.rooms, ...group.rooms]);
				} else {
					mergedGroups.push(group);
				}
			}

			// Final pass: sort rooms by original order
			for (const group of mergedGroups) {
				group.rooms = this.rooms.filter((room) => group.rooms.has(room));
				group.sessions = Array.from(group.sessions);
			}
			return mergedGroups
		}
	},
	methods: {
		scrollToNow(opts) {
			const grids = this.$refs.gridSchedules || []
			for (const grid of grids) {
				grid?.scrollToNow?.(opts)
			}
		}
	},
}
</script>
<style lang="stylus">
@media print
	.c-grid-schedule-wrapper > .c-grid-schedule:not(:last-child)
		break-after: page
		page-break-after: always
</style>
