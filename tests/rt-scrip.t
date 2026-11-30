#!/usr/bin/perl
# deploy/rt-scrip.pl and rt-scrip-condition.pl, run as RT runs them (their code is the body of a sub
# whose $self is the scrip), against stand-ins for RT's objects and HTTP::Tiny's post: which events
# fire, what the delivery carries and how it is signed, and that a failure only logs.
use strict;
use warnings;
use Test::More;
use Digest::SHA ();
use HTTP::Tiny  ();
use JSON        ();
use File::Temp  ();

sub slurp { my $path = shift; open( my $fh, '<', $path ) or die "$path: $!"; local $/; return <$fh> }

package Stub {
    our $AUTOLOAD;
    sub new { my ( $class, %fields ) = @_; return bless {%fields}, $class }
    sub AUTOLOAD {
        my $self = shift;
        ( my $name = $AUTOLOAD ) =~ s/.*:://;
        return if $name eq 'DESTROY';
        my $value = $self->{$name};
        return ref $value eq 'CODE' ? $value->(@_) : $value;
    }
}

my ( %config, @warnings );
{
    no warnings 'once';
    *RT::Config = sub { 'RT::Config' };
    *RT::Logger = sub { 'RT::Logger' };
    *RT::Config::Get     = sub { $config{ $_[1] } };
    *RT::Logger::warning = sub { push @warnings, $_[1] };
}

my @posts;
our $reply = { success => 1, status => 200, reason => 'OK' };
{
    no warnings 'redefine';
    *HTTP::Tiny::post = sub { my ( undef, $url, $options ) = @_; push @posts, [ $url, $options ]; return $reply };
}

my $condition = eval 'sub { my $self = shift; ' . slurp('deploy/rt-scrip-condition.pl') . "\n}" or die $@;
my $action    = eval 'sub { my $self = shift; ' . slurp('deploy/rt-scrip.pl') . "\n}"           or die $@;

my $when = Stub->new( Unix => 1796083200, W3CDTF => sub { '2026-12-01T00:00:00Z' } );
my $ticket = Stub->new(
    Id             => 7,
    QueueObj       => Stub->new( Name => 'Professional' ),
    Subject        => 'Map the gravel roads',
    Status         => 'new',
    CreatorObj     => Stub->new( EmailAddress => 'Prime@Example.com', Name => 'prime' ),
    Requestors     => Stub->new( MemberEmailAddresses => sub { ('Scott@Example.com') } ),
    CreatedObj     => $when,
    LastUpdatedObj => $when,
);
sub scrip { my ( $type, $field ) = @_; Stub->new( TicketObj => $ticket, TransactionObj => Stub->new( Type => $type, Id => 41, Field => $field ) ) }

subtest 'the condition fires on create, correspond and a status change, nothing else' => sub {
    ok( $condition->( scrip($_) ), $_ ) for qw(Create Correspond Status);
    ok( $condition->( scrip( 'Set', 'Status' ) ), 'Set of Status' );
    ok( !$condition->( scrip( 'Set', 'Owner' ) ), 'Set of Owner' );
    ok( !$condition->( scrip('Comment') ), 'Comment' );
};

my $secret = File::Temp->new;
print {$secret} "  s3cret \n";
close $secret;
%config = ( AshigaruWebhookURL => 'https://desk.example.com/webhook/rt', AshigaruWebhookSecretFile => "$secret" );

for my $case ( [ Create => 'create' ], [ Correspond => 'correspond' ], [ Status => 'status' ] ) {
    my ( $type, $event ) = @$case;
    subtest "$type is delivered as $event, signed over its body" => sub {
        @posts = @warnings = ();
        is( $action->( scrip($type) ), 1, 'the action returns 1' );
        is( scalar @posts, 1, 'one delivery' );
        my ( $url, $options ) = @{ $posts[0] };
        is( $url, 'https://desk.example.com/webhook/rt', 'to the configured URL' );
        my $body = $options->{content};
        is( $options->{headers}{'X-RT-Signature-256'},
            'sha256=' . Digest::SHA::hmac_sha256_hex( $body, 's3cret' ), 'HMAC-SHA256 with the trimmed secret' );
        is( $options->{headers}{'Content-Type'}, 'application/json', 'as JSON' );
        is_deeply(
            JSON->new->decode($body),
            {   event        => $event,
                transaction  => 41,
                id           => 7,
                queue        => 'Professional',
                subject      => 'Map the gravel roads',
                status       => 'new',
                creator      => 'prime@example.com',
                requestors   => ['scott@example.com'],
                created      => '2026-12-01T00:00:00Z',
                last_updated => '2026-12-01T00:00:00Z',
            },
            'the ticket fields, lowercased addresses, and no text'
        );
        is_deeply( \@warnings, [], 'nothing logged' );
    };
}

subtest 'a failed delivery only logs, and the update goes on' => sub {
    @posts = @warnings = ();
    local $reply = { success => 0, status => 503, reason => 'Service Unavailable' };
    is( $action->( scrip('Create') ), 1, 'the action still returns 1' );
    like( $warnings[0], qr/ticket 7 not delivered: HTTP 503 Service Unavailable/, 'one warning' );
};

subtest 'a missing or empty secret logs and sends nothing' => sub {
    @posts = @warnings = ();
    local $config{AshigaruWebhookSecretFile} = '/nonexistent/secret';
    is( $action->( scrip('Create') ), 1, 'missing: returns 1' );
    like( $warnings[0], qr/cannot read \/nonexistent\/secret/, 'missing: says why' );
    my $empty = File::Temp->new;
    close $empty;
    @warnings = ();
    local $config{AshigaruWebhookSecretFile} = "$empty";
    $action->( scrip('Create') );
    like( $warnings[0], qr/is empty/, 'empty: says why' );
    is( scalar @posts, 0, 'nothing sent' );
};

done_testing;
