package io.aegis.core.web;

import io.aegis.core.raft.RaftServerHolder;
import org.apache.ratis.proto.RaftProtos.RaftPeerRole;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.CrossOrigin;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.List;
import java.util.Map;

/**
 * Lightweight read-only HTTP surface for inspecting cluster state.
 * Mirrors the data the dashboard (M10) and chaos harness (M9) will consume.
 *
 * <p>{@link CrossOrigin} is wide-open by design — these endpoints are
 * read-only and only useful when paired with a running cluster on the
 * operator's own machine. Browser-side dashboards (M10) need it to hit
 * each node directly without a proxy.</p>
 */
@RestController
@RequestMapping("/cluster")
@CrossOrigin(origins = "*", methods = { org.springframework.web.bind.annotation.RequestMethod.GET })
public class ClusterController {

    private final RaftServerHolder holder;

    public ClusterController(RaftServerHolder holder) {
        this.holder = holder;
    }

    @GetMapping("/status")
    public ResponseEntity<Map<String, Object>> status() {
        final var role = holder.currentRole().orElse(null);
        final var last = holder.lastAppliedTermIndex().orElse(null);
        final String leaderId = resolveLeaderId(role);

        Map<String, Object> body = new java.util.LinkedHashMap<>();
        body.put("selfId", holder.selfId());
        body.put("groupId", holder.raftGroup().getGroupId().getUuid().toString());
        body.put("role", role != null ? role.getRole().name() : RaftPeerRole.UNRECOGNIZED.name());
        body.put("leaderId", leaderId);
        body.put("lastAppliedTerm", last != null ? last.getTerm() : -1L);
        body.put("lastAppliedIndex", last != null ? last.getIndex() : -1L);
        body.put("started", holder.isStarted());
        return ResponseEntity.ok(body);
    }

    @GetMapping("/peers")
    public ResponseEntity<List<Map<String, Object>>> peers() {
        final var peers = holder.peers().stream()
                .map(p -> Map.<String, Object>of(
                        "id", p.getId().toString(),
                        "address", p.getAddress(),
                        "priority", p.getPriority()))
                .toList();
        return ResponseEntity.ok(peers);
    }

    @GetMapping("/leader")
    public ResponseEntity<Map<String, Object>> leader() {
        final var role = holder.currentRole().orElse(null);
        Map<String, Object> body = new java.util.LinkedHashMap<>();
        body.put("isLeader", holder.isLeader());
        body.put("selfId", holder.selfId());
        body.put("leaderId", resolveLeaderId(role));
        return ResponseEntity.ok(body);
    }

    /** Resolve the cluster leader's node id from whatever role state we hold.
     *
     *  Three cases:
     *  - this node is the leader → return our own selfId
     *  - this node is a follower → return the leader id reported by Ratis
     *  - role is unknown / candidate → null (caller should fall through to
     *    another node in the cluster)
     */
    private String resolveLeaderId(org.apache.ratis.proto.RaftProtos.RoleInfoProto role) {
        if (role == null) {
            return null;
        }
        if (role.hasLeaderInfo()) {
            return holder.selfId();
        }
        if (role.hasFollowerInfo() && role.getFollowerInfo().hasLeaderInfo()) {
            return role.getFollowerInfo().getLeaderInfo().getId().getId().toStringUtf8();
        }
        return null;
    }
}
