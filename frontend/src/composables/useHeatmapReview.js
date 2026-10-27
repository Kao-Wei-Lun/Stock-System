import {reactive} from 'vue';
// Both heatmaps share the selected clock; chart metric/type remains independent.
export const heatmapReview=reactive({mode:'live',day:'',cutoff:'',basis:'as_observed',initialized:false});
